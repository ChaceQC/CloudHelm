import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NewTaskEmptyStage, SessionTrackBar } from "../components/agent-conversation";
import type { DeliveryProgressView } from "../components/DeliveryProgress";
import { ShellHeader } from "../components/ShellHeader";
import { ConversationalWorkspace } from "../components/workspace/ConversationalWorkspace";
import { TaskContextRail } from "../components/workspace/TaskContextRail";
import { TaskThreadSidebar } from "../components/workspace/TaskThreadSidebar";
import { HubClock } from "../lib/hubTime";
import type { AppNavigation, AppPage } from "../lib/navigation";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import { UxModeProvider, useUxMode } from "../lib/uxMode";
import type { ThemePreference } from "../lib/windowTheme";
import { createTauriEventBus } from "../test/setup";
import type {
  AgentSessionTimelinePage,
  CreateProjectTask,
  EngineeringRef,
  HumanTestSession,
  MergeQueueEntry,
  ModelConfigCatalogView,
  Project,
  ProjectOverview,
  RepositoryListView,
  RepositoryView,
  ReworkIssueView,
  SourceRevisionListView,
  SourceRevisionView,
  Task,
  TaskAgentRunDetail,
  TaskAgentSessionSummary,
  TaskAgentSummary,
  TaskMergeQueueView,
  TaskReworkView,
  TaskSummaryItem,
  VerificationListView,
  VerificationSummaryItem,
  WorkItemCapabilities,
} from "../types";
import type { Hub } from "../useHub";

const invokeMock = vi.fn<(...args: unknown[]) => Promise<unknown>>(async () => ({}));
const isTauriMock = vi.fn<() => boolean>(() => true);
const tauriBus = createTauriEventBus();

vi.mock("@tauri-apps/api/core", () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
  isTauri: () => isTauriMock(),
}));

vi.mock("@tauri-apps/api/event", () => ({
  listen: (...args: Parameters<typeof tauriBus.listen>) => tauriBus.listen(...args),
}));

const ALL_TASK_ACTIONS: ProjectOverview["available_actions"] = [
  "resource.read",
  "project.manage",
  "task.command",
  "task.cancel",
  "workspace.write",
  "fact.archive",
  "operation.query",
  "human_test.enter",
  "human_test.pass",
  "human_test.request_changes",
  "human_test.skip",
];

function makeRef(
  kind: EngineeringRef["kind"],
  objectId: string,
  revision = "1",
): EngineeringRef {
  return {
    kind,
    object_id: objectId,
    revision,
    authority: "hub",
    digest: `sha256:${objectId}-digest`,
    digest_algorithm: "sha256",
  };
}

function createNav(): AppNavigation {
  return {
    goPage: vi.fn(),
    openSettings: vi.fn(),
    openTasksTab: vi.fn(),
    openTask: vi.fn(),
    openVerification: vi.fn(),
    openMergeQueue: vi.fn(),
    openActions: vi.fn(),
    openDeploy: vi.fn(),
    openTargets: vi.fn(),
    openIncident: vi.fn(),
    openPlan: vi.fn(),
    openRelease: vi.fn(),
    openDelivery: vi.fn(),
    openObject: vi.fn(),
    openOperation: vi.fn(),
    openDrawer: vi.fn(),
    openConfigureEnvironment: vi.fn(),
  };
}

function createSampleProject(overrides: Partial<Project> = {}): Project {
  return {
    schema_revision: "identity-r1",
    project_id: "proj-demo",
    name: "订单中心",
    owner_user_id: "user-linqing",
    revision: 5,
    permission_revision: 3,
    policy_revision: 1,
    automation: {
      default_budget_amount: "20.00",
      default_budget_currency: "USD",
      max_auto_continue_rounds: 3,
      max_auto_rework_attempts: 2,
      incident_investigation_budget_amount: "5.00",
      default_deployment_binding_ids: ["bind-prod"],
      delivery_policy: {
        target_branch: "refs/heads/main",
        default_resources: null,
        acceptance: "project",
        release: "manual",
        auto_deploy: false,
        monitoring: "environment",
        incident_actions: ["investigate", "restart"],
        auto_close_resolved_incidents: false,
      },
      web_access_enabled: false,
      web_allowed_domains: [],
      default_human_test: "disabled",
      default_human_test_skip_allowed: false,
    },
    ...overrides,
  };
}

function createSampleOverview(
  project: Project = createSampleProject(),
  availableActions: ProjectOverview["available_actions"] = ALL_TASK_ACTIONS,
): ProjectOverview {
  return {
    schema_revision: "overview-r1",
    stream_id: "stream-demo",
    cursor: 36,
    permission_revision: 3,
    captured_at: "2026-12-29T02:00:00Z",
    project,
    available_actions: availableActions,
    counts: {
      tasks_total: 5,
      tasks_active: 2,
      environments_total: 1,
      releases_total: 1,
      plans_total: 1,
      plans_pending_approval: 0,
      incidents_open: 0,
      config_todos_open: 0,
      human_tests_pending: 0,
    },
    environments: [],
  };
}

function createMockHub(overrides: Partial<Hub> = {}): Hub {
  const project = overrides.project === undefined ? createSampleProject() : overrides.project;
  const availableActions = overrides.availableActions ?? ALL_TASK_ACTIONS;
  const overviewActions = ALL_TASK_ACTIONS.filter(action => availableActions.includes(action));
  const overview = overrides.overview === undefined
    ? (project ? createSampleOverview(project, overviewActions) : null)
    : overrides.overview;
  const writable = overrides.writable ?? true;
  const connectedLive = overrides.connectedLive ?? true;

  return {
    identity: {
      schema_revision: "identity-r1",
      user_id: "user-linqing",
      username: "linqing",
      display_name: "林清",
      session_id: "sess-desktop-01",
      expires_at: "2026-12-29T10:00:00Z",
      access_expires_at: "2026-12-29T02:30:00Z",
    },
    savedAccounts: [],
    currentHubUrl: "https://hub.example.com",
    currentAccountId: "acct-linqing",
    autoLoggingInAccount: null,
    projects: project ? [project] : [],
    projectsNextCursor: null,
    loadingMoreProjects: false,
    loadMoreProjects: vi.fn(async () => {}),
    reloadProjects: vi.fn(async () => {}),
    selectedProjectId: project?.project_id ?? "",
    overview,
    project,
    environments: overview?.environments ?? [],
    counts: overview?.counts ?? null,
    availableActions,
    inbox: null,
    inboxError: "",
    connection: "live",
    projectAccessDenied: false,
    projectAccessError: "",
    error: "",
    events: [],
    previewRevision: 0,
    domainRevs: INITIAL_DOMAIN_REVS,
    deletedObjects: {},
    deletedObjectVersions: {},
    deletedIdsOf: vi.fn(() => new Set<string>()),
    scopeEpoch: 1,
    now: () => Date.parse("2026-12-29T02:00:00Z"),
    stackHealth: {
      status: "healthy",
      checked_at: "2026-12-29T02:00:00Z",
      database: {
        ready: true,
        installation_id: "inst-demo",
        business_revision: "20260401_0001",
        application_version: "0.35.0",
      },
      worker: { online: true, detail: "lock_active" },
      resource_host: { configured: true, reachable: true },
      remote_channel: { target_count: 1, online_target_count: 1, stale_target_count: 0 },
      engineering_registered: true,
      hub_monitor_configured: true,
      warnings: [],
    },
    refreshStackHealth: vi.fn(async () => null),
    receipt: null,
    lastFeedback: null,
    receiptHistory: [],
    refreshReceiptOperations: vi.fn(async () => {}),
    pending: [],
    inFlightKeys: new Set<string>(),
    isBusy: vi.fn(() => false),
    refreshSavedAccounts: vi.fn(async () => []),
    loginPassword: vi.fn(async () => ({ ok: true })),
    loginPairing: vi.fn(async () => ({ ok: true })),
    loginSavedAccount: vi.fn(async () => ({ ok: true })),
    removeSavedAccount: vi.fn(async () => {}),
    setAccountAutoLogin: vi.fn(async () => {}),
    cancelAutoLogin: vi.fn(async () => {}),
    switchToLoginPicker: vi.fn(async () => {}),
    changePassword: vi.fn(async () => ({
      user_id: "user-linqing",
      password_updated_at: "2026-12-29T02:00:00Z",
    })),
    disconnect: vi.fn(async () => {}),
    selectProject: vi.fn(),
    refresh: vi.fn(async () => {}),
    refreshInbox: vi.fn(async () => {}),
    query: vi.fn(async () => {
      throw new Error("未配置 query 模拟响应");
    }),
    postRead: vi.fn(async () => {
      throw new Error("未配置 postRead 模拟响应");
    }),
    command: vi.fn(async () => ({ ok: true })),
    submitSecret: vi.fn(async () => {
      throw new Error("未配置 submitSecret 模拟响应");
    }),
    openPreview: vi.fn(async () => {}),
    closePreviews: vi.fn(),
    subscribeServiceLogs: vi.fn(async () => "sub-logs-01"),
    unsubscribeServiceLogs: vi.fn(),
    unsubscribeStream: vi.fn(),
    generation: "gen-main",
    clearError: vi.fn(),
    retry: vi.fn(async () => ({ ok: true })),
    writable,
    connectedLive,
    can: vi.fn((action: string) => writable && availableActions.includes(action)),
    whyCannot: vi.fn((action?: string) => {
      if (!writable) return "需保持实时连接状态才能写入";
      if (action && !availableActions.includes(action)) return `当前账号没有「${action}」权限`;
      return undefined;
    }),
    ...overrides,
  };
}

function createSampleRepository(overrides: Partial<RepositoryView> = {}): RepositoryView {
  return {
    repository_id: "repo-orders",
    project_id: "proj-demo",
    source_revision: 3,
    kind: "external",
    repository_url: "https://github.com/acme/order-service.git",
    credential_id: null,
    target_branch: "refs/heads/main",
    subdirectory: "",
    latest_source_revision_id: "rev-001",
    latest_commit: "a1b2c3d4e5f60718293a",
    source: {
      schema_revision: "workspace-git-r1",
      project_id: "proj-demo",
      source_id: "src-orders",
      source_revision: 3,
      kind: "external",
      target_branch: "refs/heads/main",
      source_prefix: "",
      object_format: "sha1",
      access_mode: "read_write",
    },
    latest_commit_summary: {
      sha: "a1b2c3d4e5f60718293a",
      subject: "feat: 初始化订单服务",
      authored_at: "2026-12-29T01:00:00Z",
    },
    registered_at: "2026-12-28T01:00:00Z",
    updated_at: "2026-12-29T01:00:00Z",
    ...overrides,
  };
}

function createSampleSourceRevision(
  overrides: Partial<SourceRevisionView> = {},
): SourceRevisionView {
  return {
    source_revision_id: "rev-001",
    project_id: "proj-demo",
    repository_id: "repo-orders",
    branch: "refs/heads/main",
    commit_sha: "a1b2c3d4e5f60718293a",
    subdirectory: "",
    tree_id: "tree-001",
    file_manifest_digest: "sha256:manifest-rev-001",
    git_ref: "refs/heads/main",
    origin_kind: "git_url",
    origin_operation_id: "op-import-01",
    digest: "sha256:rev-001",
    created_at: "2026-12-29T01:00:00Z",
    source_ref: {
      kind: "source",
      object_id: "src-orders",
      revision: "a1b2c3d4e5f60718293a",
      authority: "projects",
      digest: "sha256:manifest-rev-001",
      digest_algorithm: "sha256",
    },
    commit_summary: {
      sha: "a1b2c3d4e5f60718293a",
      subject: "feat: 初始化订单服务",
      authored_at: "2026-12-29T01:00:00Z",
    },
    ...overrides,
  };
}

function createSampleModelCatalog(
  overrides: Partial<ModelConfigCatalogView> = {},
): ModelConfigCatalogView {
  return {
    schema_revision: "model-config-r2",
    project_id: "proj-demo",
    can_manage_global: true,
    can_manage_project: true,
    secret_store_ready: true,
    project_configs: [
      {
        config_id: "cfg-main",
        revision: 1,
        scope_kind: "project",
        project_id: "proj-demo",
        display_name: "主力 OpenAI",
        api_protocol: "openai_responses",
        base_url: "https://api.openai.example/v1",
        auth_mode: "secret_store",
        has_secret: true,
        secret_version_id: "sec-1",
        key_hint: "sk-***11",
        request_options: {
          send_openai_store: false,
          service_tier: null,
          reasoning_effort: "medium",
          temperature: null,
          extra_headers: {},
        },
        models: [
          {
            model_id: "gpt-5.4",
            display_name: "GPT 5.4",
            context_window_tokens: 200000,
            max_output_tokens: 16384,
            response_model_match: "exact",
            default_reasoning_effort: "medium",
            default_service_tier: null,
            pricing: {
              basis: "custom",
              currency: "USD",
              token_unit: 1000000,
              short: null,
              long_context_threshold_tokens: null,
              long: null,
              missing_cache_policy: "strict",
              service_tier_multipliers: {},
            },
          },
        ],
        default_model_name: "gpt-5.4",
        price_revision: "r1",
        enabled: true,
        is_scope_default: true,
        is_effective_default: true,
        created_at: "2026-12-29T01:00:00Z",
      },
    ],
    global_configs: [],
    effective_default: {
      scope_kind: "project",
      project_id: "proj-demo",
      config_id: "cfg-main",
      revision: 1,
      model_name: "gpt-5.4",
      reason: "project_explicit_default",
    },
    official_presets: [],
    ...overrides,
  };
}

function createSampleTaskSummary(overrides: Partial<TaskSummaryItem> = {}): TaskSummaryItem {
  return {
    task_id: "task-01",
    project_id: "proj-demo",
    title: "重构结算并发锁",
    pinned: false,
    pinned_at: null,
    state: "active",
    version: 5,
    control_revision: 2,
    input_validity_revision: 1,
    input_status: "valid",
    ordinary_progress_closed: false,
    delivery_id: "deliv-01",
    source_id: "src-orders",
    source_branch: "refs/heads/feat/checkout-lock",
    target_branch: "refs/heads/main",
    stage: "developing",
    workflow: {
      mode: "full",
      after_code: "merge",
      run_build: true,
      run_acceptance: true,
      release_mode: "inherit",
      deployment_binding_ids: null,
    },
    workflow_stages: ["start", "develop", "verify", "merge", "release"],
    attention: null,
    cancellation: null,
    work_item_count: 1,
    subagent_count: 0,
    active_subagent_count: 0,
    changed_files_count: 0,
    lines_added: 0,
    lines_removed: 0,
    created_at: "2026-12-29T01:30:00Z",
    updated_at: "2026-12-29T01:55:00Z",
    ...overrides,
  };
}

function createSampleTask(overrides: Partial<Task> = {}): Task {
  return {
    task_id: "task-01",
    project_id: "proj-demo",
    delivery_id: "deliv-01",
    title: overrides.declaration?.title ?? "重构结算并发锁",
    pinned: false,
    pinned_at: null,
    state: "active",
    version: 5,
    control_revision: 2,
    input_validity_revision: 1,
    declaration: {
      title: "重构结算并发锁",
      goal: "防止高并发场景下重复扣减库存与重复创建订单",
      requirement_ref: makeRef("requirement", "req-01"),
      acceptance_assets_ref: makeRef("acceptance_assets", "acc-01"),
      source_ref: makeRef("source", "src-orders", "a1b2c3d4e5f6"),
      source_prefix: null,
      target_branch: "refs/heads/main",
      budget: { amount: "20.00", currency: "USD" },
      resource_scope_ref: makeRef("resource_binding", "res-01"),
      human_test_policy_ref: makeRef("policy", "pol-ht-01"),
      workflow: {
        mode: "full",
        after_code: "merge",
        run_build: true,
        run_acceptance: true,
        release_mode: "inherit",
        deployment_binding_ids: null,
      },
    },
    latest_composition: null,
    cancellation: null,
    completion_report_id: null,
    input_status: "valid",
    ordinary_progress_closed: false,
    stage: "verifying",
    attention: null,
    work_items: [
      {
        work_item_id: "wi-main-01",
        revision: 2,
        state: "running",
        required: true,
        goal: "实现分布式锁与幂等测试",
        blocked_reason: null,
        accepted_input_set_ref: null,
        owner_session_id: "sess-main-01",
        waiting_for: [],
        submitted_candidate_id: null,
        dependency_candidates: {},
      },
    ],
    blockers: [],
    ...overrides,
  };
}

function createSampleWorkItemCapabilities(
  taskId: string,
  workItemId: string,
): WorkItemCapabilities {
  const cap = {
    available: true,
    reason: "ready",
    gate_phase: "none" as const,
    evidence_refs: [],
    runner_evidence_ref: null,
    policy_ref: null,
  };
  return {
    task_id: taskId,
    work_item_id: workItemId,
    work_item_revision: 2,
    authorization_revision: 1,
    prerequisites: [],
    managed_source: cap,
    build: cap,
    build_candidate_mutable_paths: [],
    project_descriptor_kind: "compose",
    declared_test_suites: ["unit"],
    declared_lint_targets: ["lint"],
    formal_preview: cap,
    human_test: cap,
    human_test_skip_allowed: false,
  };
}

function createSampleSessionSummary(
  overrides: Partial<TaskAgentSessionSummary> = {},
): TaskAgentSessionSummary {
  return {
    session_id: "sess-main-01",
    version: 3,
    state: "running",
    parent_session_id: null,
    session_kind: "primary",
    title: "主开发会话",
    work_item_id: "wi-main-01",
    policy: {
      role: "developer",
      model_config_id: "cfg-main",
      model_config_revision: "1",
      model_name: "gpt-5.4",
      api_protocol: "openai_responses",
      pricing_basis: "custom",
      pricing_currency: "USD",
      reasoning_effort: "medium",
      service_tier: null,
      max_output_tokens: 16384,
    },
    last_activity_at: "2026-12-29T01:58:00Z",
    last_context_tokens: 120000,
    last_context_window_tokens: 200000,
    last_output_tps: 46.8,
    last_metrics: null,
    cumulative_usage: {
      request_count: 4,
      known_usage_request_count: 4,
      unknown_usage_request_count: 0,
      input_tokens: 240000,
      cached_input_tokens: 120000,
      cache_write_tokens: 5000,
      output_tokens: 16000,
      total_tokens: 256000,
    },
    runs: [
      {
        run_id: "run-primary-01",
        state: "succeeded",
        request_count: 2,
        reserved_cost: "0.25",
        created_at: "2026-12-29T01:40:00Z",
        started_at: "2026-12-29T01:40:01Z",
        deadline_at: null,
        tool_protocol_revision: "named-r7",
        reason_code: null,
        handoff_summary: null,
        work_item_id: "wi-main-01",
        work_item_revision: 2,
      },
    ],
    ...overrides,
  };
}

function createSampleAgentSummary(overrides: Partial<TaskAgentSummary> = {}): TaskAgentSummary {
  const defaultBudget = {
    currency: "USD" as const,
    budget_limit: "20.00",
    known_calculated_cost: "3.20",
    known_billed_cost: "3.15",
    effective_budget_cost: "4.00",
    remaining_budget: "16.00",
    unknown_request_count: 1,
    unknown_reserved_cost: "0.80",
  };

  return {
    task_id: "task-01",
    project_id: "proj-demo",
    state: "active",
    version: 5,
    control_revision: 2,
    input_validity_revision: 1,
    input_status: "valid",
    ordinary_progress_closed: false,
    work_items: [
      {
        work_item_id: "wi-main-01",
        revision: 2,
        state: "running",
        required: true,
        goal: "实现分布式锁与幂等测试",
        owner_session_id: "sess-main-01",
        blocked_reason: null,
        workspace_id: "ws-main-01",
        handoff_id: null,
        handoff_state: "agent_owned",
        materialization_operation_id: "op-mat-01",
        capabilities: createSampleWorkItemCapabilities("task-01", "wi-main-01"),
        budget: defaultBudget,
      },
    ],
    sessions: [
      createSampleSessionSummary(),
      createSampleSessionSummary({
        session_id: "sess-sub-01",
        parent_session_id: "sess-main-01",
        session_kind: "subagent_write",
        title: "补齐支付单测",
        state: "running",
        runs: [
          {
            run_id: "run-sub-01",
            state: "running",
            request_count: 1,
            reserved_cost: "0.10",
            created_at: "2026-12-29T01:50:00Z",
            started_at: "2026-12-29T01:50:02Z",
            deadline_at: null,
            tool_protocol_revision: "named-subagent-write-r1",
            reason_code: null,
            handoff_summary: null,
            work_item_id: "wi-main-01",
            work_item_revision: 2,
          },
        ],
      }),
      createSampleSessionSummary({
        session_id: "sess-sub-02",
        parent_session_id: "sess-main-01",
        session_kind: "subagent_readonly",
        title: "核查订单表索引",
        state: "queued",
        runs: [],
      }),
      createSampleSessionSummary({
        session_id: "sess-sub-03",
        parent_session_id: "sess-main-01",
        session_kind: "subagent_readonly",
        title: "检查错误码文档",
        state: "completed",
        runs: [],
      }),
    ],
    waits: [],
    budget: defaultBudget,
    fees: {
      scope: "listed_runs",
      currency: "USD",
      known_calculated_cost: "3.20",
      known_billed_cost: "3.15",
      unknown_request_count: 1,
      unknown_reserved_cost: "0.80",
      effective_budget_cost: "4.00",
    },
    truncated: false,
    ...overrides,
  };
}

function createSampleRunDetail(overrides: Partial<TaskAgentRunDetail> = {}): TaskAgentRunDetail {
  return {
    run_id: "run-primary-01",
    state: "succeeded",
    request_count: 2,
    reserved_cost: "0.25",
    created_at: "2026-12-29T01:40:00Z",
    started_at: "2026-12-29T01:40:01Z",
    deadline_at: null,
    tool_protocol_revision: "named-r7",
    reason_code: null,
    handoff_summary: null,
    work_item_id: "wi-main-01",
    work_item_revision: 2,
    session_id: "sess-main-01",
    outcome: "tool_requests",
    tool_timeline: [],
    requests: [
      {
        request_record_id: "req-rec-01",
        state: "observed",
        service_tier: null,
        reserved_cost: "0.20",
        calculated_cost: "0.18",
        billed_amount: "0.18",
        billed_currency: "USD",
        observation_revision: 1,
        reconciliation_evidence_ref: null,
        model_name: "gpt-5.4",
        input_tokens: 12000,
        cached_input_tokens: 6000,
        output_tokens: 800,
        latency_ms: 1400,
        created_at: "2026-12-29T01:40:05Z",
      },
      {
        request_record_id: "req-rec-02",
        state: "unknown",
        service_tier: null,
        reserved_cost: "0.15",
        calculated_cost: null,
        billed_amount: null,
        billed_currency: null,
        observation_revision: null,
        reconciliation_evidence_ref: null,
        model_name: "gpt-5.4",
        input_tokens: null,
        cached_input_tokens: null,
        output_tokens: null,
        latency_ms: null,
        created_at: "2026-12-29T01:41:00Z",
      },
    ],
    evidence_refs: [],
    handoff: null,
    truncated: false,
    task_id: "task-01",
    workspace_id: "ws-main-01",
    input_set_ref: makeRef("input_set", "input-01"),
    waits: [],
    operation_ids: ["op-ws-edit-001", "op-test-run-002"],
    verification_report_id: null,
    ...overrides,
  };
}

function createSampleMergeEntry(overrides: Partial<MergeQueueEntry> = {}): MergeQueueEntry {
  return {
    entry_id: "mq-01",
    command_id: "cmd-mq-01",
    project_id: "proj-demo",
    task_id: "task-01",
    version: 5,
    control_revision: 2,
    input_validity_revision: 1,
    source_input_set_ref: makeRef("input_set", "input-01"),
    source: createSampleRepository().source,
    candidate: {
      binding: {
        workspace_id: "ws-main-01",
        project_id: "proj-demo",
        task_id: "task-01",
        work_item_id: "wi-main-01",
        owner_user_id: "user-linqing",
        source_id: "src-orders",
        source_revision: 3,
        source_revision_id: "rev-001",
        base_commit: "a1b2c3d4e5f60718293a",
        workspace_revision: 4,
        write_generation: 2,
      },
      source_revision_id: "rev-001",
      candidate_kind: "workspace_candidate",
      candidate_id: "cand-01",
      candidate_commit: "ff001122334455667788",
      parent_commit: "a1b2c3d4e5f60718293a",
      freeze_operation_id: "op-freeze-01",
      storage_id: "store-01",
      manifest_digest: "sha256:cand-01",
    },
    state: "awaiting_evidence",
    attempt_id: "att-01",
    acceptance_mode: "commands",
    review_id: null,
    verification_report_id: null,
    build_operation_id: null,
    apply_command_id: null,
    created_at: "2026-12-29T01:50:00Z",
    ...overrides,
  };
}

function createSampleVerificationItem(
  overrides: Partial<VerificationSummaryItem> = {},
): VerificationSummaryItem {
  return {
    report_id: "rep-01",
    candidate_id: "cand-01",
    round_id: "round-01",
    result: "passed",
    applicability: "valid",
    usable: true,
    reason_code: "all_checks_passed",
    evidence_ref: makeRef("evidence", "ev-rep-01"),
    passed_count: 8,
    failed_count: 1,
    observed_at: "2026-12-29T01:52:00Z",
    ...overrides,
  };
}

function createSampleReworkIssue(overrides: Partial<ReworkIssueView> = {}): ReworkIssueView {
  return {
    schema_revision: "rework-r1",
    issue_id: "issue-01",
    task_id: "task-01",
    work_item_id: "wi-main-01",
    owner_session_id: "sess-main-01",
    source_kind: "review",
    source_id: "rev-issue-01",
    candidate_id: "cand-01",
    candidate_commit: "ff001122334455667788",
    source_input_set_ref: makeRef("input_set", "input-01"),
    evidence_refs: [],
    fingerprint: "fp-01",
    title: "补充超时解锁保护",
    reason: "锁续期失败时需要释放资源",
    severity: "blocking",
    path: "src/checkout/lock.py",
    line: 42,
    check_ids: [],
    previous_issue_ids: [],
    control_revision: 2,
    input_validity_revision: 1,
    state: "open",
    resolution: null,
    ...overrides,
  };
}

function createSampleHumanTestSession(
  overrides: Partial<HumanTestSession> = {},
): HumanTestSession {
  const inputRef = makeRef("input_set", "input-01");
  return {
    schema_revision: "human-test-r1",
    session_id: "ht-sess-01",
    command_id: "cmd-ht-01",
    project_id: "proj-demo",
    task_id: "task-01",
    round_id: "round-01",
    revision: 1,
    task_version: 5,
    control_revision: 2,
    input_validity_revision: 1,
    candidate_id: "cand-01",
    candidate_ref: makeRef("candidate", "cand-01"),
    verification_report_id: "rep-01",
    verification_report_ref: makeRef("evidence", "ev-rep-01"),
    build_operation_id: "op-build-01",
    build_evidence_ref: makeRef("build", "op-build-01"),
    verification_mode: "live_preview",
    passed_check_ids: ["check-api"],
    source_input_set_ref: inputRef,
    final_input_set_ref: inputRef,
    input_set: {
      protocol_revision: "decisions-r1",
      input_set_id: "input-01",
      canonicalization: "rfc8785-reference-set-r1",
      references: [inputRef],
      set_digest: "sha256:input-01",
    },
    artifact_refs: [],
    requirement_ref: makeRef("requirement", "req-01"),
    acceptance_assets_ref: makeRef("acceptance_assets", "acc-01"),
    policy_ref: makeRef("policy", "pol-ht-01"),
    policy: {
      record_kind: "human_policy",
      is_completion_gate: true,
      skip_allowed: false,
    },
    test_config_ref: makeRef("environment_config", "cfg-01"),
    dataset_ref: makeRef("parameter_set", "data-01"),
    tester: { kind: "human", subject_id: "user-linqing", delegator_id: null },
    tester_display_name: "林清",
    environment_id: "preview-env-01",
    environment_ref: makeRef("environment", "preview-env-01"),
    state: "awaiting_human",
    preparation_reason: null,
    wait_condition_id: "wait-01",
    entry_authorization_decision_id: "auth-01",
    access_authorization_decision_id: "auth-02",
    created_at: "2026-12-29T01:53:00Z",
    ready_at: "2026-12-29T01:54:00Z",
    expires_at: "2026-12-29T03:54:00Z",
    last_human_activity_at: null,
    idle_warning_at: null,
    renewed_at: null,
    ended_at: null,
    feedback: null,
    conclusion: null,
    concluded_by_display_name: null,
    conclusion_ref: null,
    ...overrides,
  };
}

function createSampleDelivery(overrides: Partial<DeliveryProgressView> = {}): DeliveryProgressView {
  return {
    project_id: "proj-demo",
    delivery_id: "deliv-01",
    origin: "requirement",
    source_id: "task-01",
    source_revision_id: "rev-001",
    source_commit: "a1b2c3d4e5f60718293a",
    target_branch: "refs/heads/main",
    project_revision: 5,
    policy: createSampleProject().automation.delivery_policy,
    workflow: {
      mode: "full",
      after_code: "merge",
      run_build: true,
      run_acceptance: true,
      release_mode: "inherit",
      deployment_binding_ids: null,
    },
    workflow_stages: ["start", "develop", "verify", "merge", "release", "deploy"],
    binding_ids: ["bind-prod"],
    parent_delivery_id: null,
    incident_id: null,
    source_deployment_id: null,
    human_test_session_id: "ht-sess-01",
    source_push_operation_id: null,
    task_id: "task-01",
    task_state: "active",
    completion_report_id: null,
    merge_entry_id: "mq-01",
    merge_state: "awaiting_evidence",
    build_operation_id: "op-build-01",
    build_step: null,
    configuration: null,
    final_check: null,
    release_check: null,
    release_id: "rel-01",
    release_valid: true,
    release_invalid_reasons: [],
    deployments: [],
    related: [],
    actions: [],
    last_completed: null,
    current: null,
    final_result: null,
    ...overrides,
  };
}

function createEmptyStageQueryMock(options?: {
  repos?: RepositoryView[];
  revisions?: SourceRevisionView[];
  catalog?: ModelConfigCatalogView;
}): Hub["query"] {
  const repos: RepositoryListView = { items: options?.repos ?? [createSampleRepository()] };
  const revisions: SourceRevisionListView = {
    items: options?.revisions ?? [createSampleSourceRevision()],
  };
  const catalog = options?.catalog ?? createSampleModelCatalog();

  return vi.fn(async (route: string) => {
    if (route.endsWith("/repositories")) return repos;
    if (route.includes("/source-revisions")) return revisions;
    if (route.endsWith("/model-configs")) return catalog;
    throw new Error(`未预期的只读查询路由：${route}`);
  }) as unknown as Hub["query"];
}

function setViewportWidth(width: number): void {
  act(() => {
    Object.defineProperty(window, "innerWidth", {
      writable: true,
      configurable: true,
      value: width,
    });
    window.dispatchEvent(new Event("resize"));
  });
}

describe("三栏对话工作台核心交互测试", () => {
  beforeEach(() => {
    setViewportWidth(1440);
    localStorage.clear();
    sessionStorage.clear();
    tauriBus.clear();
    invokeMock.mockReset();
    invokeMock.mockResolvedValue({});
    isTauriMock.mockReset();
    isTauriMock.mockReturnValue(true);
  });

  afterEach(() => {
    setViewportWidth(1440);
    localStorage.clear();
    sessionStorage.clear();
    tauriBus.clear();
  });

  describe("1. 空态居中启动页（NewTaskEmptyStage）", () => {
    it("渲染项目标题与默认仓库/生效模型，仅填需求正文提交严格匹配 CreateProjectTask 并触发 onTaskCreated", async () => {
      const user = userEvent.setup();
      const repo = createSampleRepository();
      const rev = createSampleSourceRevision();
      const onTaskCreated = vi.fn();
      const command = vi.fn<Hub["command"]>(async () => ({
        ok: true,
        receipt: {
          command_id: "cmd-create-01",
          idempotency_key: "idem-create-01",
          status: 201,
          result: { task: { task_id: "task-created-01" } },
        },
      }));
      const hub = createMockHub({
        query: createEmptyStageQueryMock({ repos: [repo], revisions: [rev] }),
        command,
      });

      render(<NewTaskEmptyStage hub={hub} onTaskCreated={onTaskCreated} />);

      expect(screen.getByRole("heading", { name: "要在 订单中心 中构建什么？" })).toBeInTheDocument();

      // 等待默认仓库、目标分支与生效默认模型加载完成
      await waitFor(() => {
        expect(screen.getByText("acme/order-service")).toBeInTheDocument();
        expect(screen.getByText("gpt-5.4")).toBeInTheDocument();
      });
      expect(screen.getByText("main")).toBeInTheDocument();

      // 不再提供手动标题输入栏，直接填写多行需求正文自动生成标题
      expect(screen.queryByLabelText("任务标题")).not.toBeInTheDocument();
      const goalInput = screen.getByLabelText("任务需求描述");

      await user.type(goalInput, "优化结算页并发下单防重逻辑{enter}补充幂等校验与单元测试");

      const submitBtn = screen.getByRole("button", { name: "开始构建" });
      expect(submitBtn).toBeEnabled();
      await user.click(submitBtn);

      await waitFor(() => {
        expect(command).toHaveBeenCalledTimes(1);
      });

      const [route, sentBody, method, opts] = command.mock.calls[0];
      expect(route).toBe("/api/projects/proj-demo/project-tasks");
      expect(method).toBe("POST");
      expect(opts).toEqual({
        lockKey: "project:proj-demo:create-task",
        suppressErrorToast: true,
      });

      const expectedPayload: CreateProjectTask = {
        title: "优化结算页并发下单防重逻辑",
        goal: "优化结算页并发下单防重逻辑\n补充幂等校验与单元测试",
        budget: { amount: "20.00", currency: "USD" },
        resource_policy: "project-development",
        human_test: "disabled",
        skip_allowed: false,
        expected_project_revision: 5,
        source_ref: rev.source_ref!,
        follow_latest: false,
        target_branch: "refs/heads/main",
      };
      expect(sentBody).toEqual(expectedPayload);
      expect(sentBody).not.toHaveProperty("collaboration_mode");
      expect(sentBody).not.toHaveProperty("model_override");
      expect(Object.keys(sentBody ?? {}).sort()).toEqual(Object.keys(expectedPayload).sort());

      expect(onTaskCreated).toHaveBeenCalledTimes(1);
      expect(onTaskCreated).toHaveBeenCalledWith("task-created-01");
      expect(goalInput).toHaveValue("");
    });

    it("展开高级选项设置 target_branch、human_test、skip_allowed 与 writable_globs 时正确写入提交载荷", async () => {
      const user = userEvent.setup();
      const onTaskCreated = vi.fn();
      const command = vi.fn<Hub["command"]>(async () => ({
        ok: true,
        receipt: {
          command_id: "cmd-create-02",
          idempotency_key: "idem-create-02",
          status: 201,
          result: { task_id: "task-created-02" },
        },
      }));
      const hub = createMockHub({
        query: createEmptyStageQueryMock(),
        command,
      });

      render(<NewTaskEmptyStage hub={hub} onTaskCreated={onTaskCreated} />);

      await waitFor(() => {
        expect(screen.getByText("acme/order-service")).toBeInTheDocument();
      });

      const advancedToggle = screen.getByRole("button", { name: "高级选项" });
      expect(advancedToggle).toHaveAttribute("aria-expanded", "false");
      await user.click(advancedToggle);
      expect(advancedToggle).toHaveAttribute("aria-expanded", "true");

      await user.type(screen.getByLabelText("目标合入分支（选填）"), "refs/heads/release/2.1");
      await user.selectOptions(screen.getByLabelText("人工测试策略"), "required");

      const skipCheckbox = screen.getByRole("checkbox", {
        name: "允许有权限的测试人员填写原因后跳过人工测试",
      });
      await user.click(skipCheckbox);
      expect(skipCheckbox).toBeChecked();

      await user.type(
        screen.getByLabelText(/可写路径 Glob（选填，每行一条）/),
        "apps/desktop/**{enter}{enter}  packages/contracts/**  ",
      );
      await user.type(screen.getByLabelText("任务需求描述"), "在发布分支补齐灰度开关与校验");
      await user.click(screen.getByRole("button", { name: "开始构建" }));

      await waitFor(() => {
        expect(command).toHaveBeenCalledTimes(1);
      });

      const sentBody = command.mock.calls[0][1];
      expect(sentBody).toMatchObject({
        title: "在发布分支补齐灰度开关与校验",
        target_branch: "refs/heads/release/2.1",
        human_test: "required",
        skip_allowed: true,
        writable_globs: ["apps/desktop/**", "packages/contracts/**"],
      });
      expect(sentBody).not.toHaveProperty("collaboration_mode");
      expect(sentBody).not.toHaveProperty("model_override");
      expect(onTaskCreated).toHaveBeenCalledWith("task-created-02");
    });

    it("缺少代码仓库或生效默认模型时展示冷启动行内引导条；缺少权限时禁用提交并提示原因", async () => {
      const user = userEvent.setup();
      const onOpenSettings = vi.fn();

      // 场景 A：无代码仓库 + 无生效默认模型
      const coldStartHub = createMockHub({
        query: createEmptyStageQueryMock({
          repos: [],
          revisions: [],
          catalog: createSampleModelCatalog({
            project_configs: [],
            global_configs: [],
            effective_default: null,
          }),
        }),
      });

      const firstRender = render(
        <NewTaskEmptyStage
          hub={coldStartHub}
          onTaskCreated={vi.fn()}
          onOpenSettings={onOpenSettings}
        />,
      );

      expect(await screen.findByText("项目尚未接入代码仓库")).toBeInTheDocument();
      expect(await screen.findByText("尚未配置生效默认模型")).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: "前往代码仓库设置" }));
      expect(onOpenSettings).toHaveBeenNthCalledWith(1, "source");

      await user.click(screen.getByRole("button", { name: "前往模型配置" }));
      expect(onOpenSettings).toHaveBeenNthCalledWith(2, "models");

      await user.type(screen.getByLabelText("任务需求描述"), "尝试在未接入仓库时提交");
      const coldSubmitBtn = screen.getByRole("button", { name: "开始构建" });
      expect(coldSubmitBtn).toBeDisabled();
      fireEvent.focus(coldSubmitBtn.parentElement as HTMLElement);
      expect(screen.getByRole("tooltip")).toHaveTextContent("请先为项目接入代码仓库并登记源码版本");
      fireEvent.blur(coldSubmitBtn.parentElement as HTMLElement);

      firstRender.unmount();

      // 场景 B：仓库与模型齐备，但缺少 workspace.write 权限
      const command = vi.fn<Hub["command"]>(async () => ({ ok: true }));
      const limitedActions = ALL_TASK_ACTIONS.filter(action => action !== "workspace.write");
      const noPermHub = createMockHub({
        availableActions: limitedActions,
        query: createEmptyStageQueryMock(),
        command,
      });

      render(<NewTaskEmptyStage hub={noPermHub} onTaskCreated={vi.fn()} />);

      await waitFor(() => {
        expect(screen.getByText("acme/order-service")).toBeInTheDocument();
      });

      await user.type(screen.getByLabelText("任务需求描述"), "检查无写入权限时的按钮状态");
      const disabledSubmitBtn = screen.getByRole("button", { name: "开始构建" });
      expect(disabledSubmitBtn).toBeDisabled();

      fireEvent.focus(disabledSubmitBtn.parentElement as HTMLElement);
      expect(screen.getByRole("tooltip")).toHaveTextContent("当前账号没有「workspace.write」权限");
      expect(command).not.toHaveBeenCalled();
    });
  });

  describe("2. 左侧任务栏（TaskThreadSidebar）", () => {
    function createSidebarBaseProps(hub: Hub) {
      return {
        hub,
        page: "tasks" as AppPage,
        collapsed: false,
        isOverlay: false,
        connected: true,
        hasProject: true,
        creatingMode: false,
        selectedTaskId: "task-a1",
        search: "",
        isSearching: false,
        activeTasks: [] as TaskSummaryItem[],
        activeLoading: false,
        activeLoadingMore: false,
        activeHasMore: false,
        activeError: "",
        closedTasks: [] as TaskSummaryItem[],
        closedTotalCount: 0,
        closedExpanded: false,
        closedLoading: false,
        closedLoadingMore: false,
        closedHasMore: false,
        closedError: "",
        inboxCount: 4,
        deployBadgeCount: 2,
        incidentCount: 1,
        userName: "林清",
        onSearchChange: vi.fn(),
        onSelectTask: vi.fn(),
        onNewTask: vi.fn(),
        onToggleClosedExpanded: vi.fn(),
        onLoadMoreActive: vi.fn(),
        onLoadMoreClosed: vi.fn(),
        onRefreshTasks: vi.fn(),
        onSelectPage: vi.fn(),
        onOpenConnection: vi.fn(),
        onExpandAndSearch: vi.fn(),
        onCloseOverlay: vi.fn(),
      };
    }

    it("展示进行中任务列表（标题、状态点、代码改动统计、活跃子 Agent 计数与 attention 提醒）并支持按需展开已收尾分组", async () => {
      const user = userEvent.setup();
      const hub = createMockHub();
      const onToggleClosedSpy = vi.fn();

      const activeTasks: TaskSummaryItem[] = [
        createSampleTaskSummary({
          task_id: "task-a1",
          title: "重构结算并发锁",
          state: "active",
          stage: "developing",
          changed_files_count: 4,
          lines_added: 128,
          lines_removed: 34,
          subagent_count: 3,
          active_subagent_count: 2,
          attention: null,
        }),
        createSampleTaskSummary({
          task_id: "task-a2",
          title: "新增退款对账导出",
          state: "waiting_input",
          stage: "needs_attention",
          changed_files_count: 2,
          lines_added: 45,
          lines_removed: 9,
          subagent_count: 0,
          active_subagent_count: 0,
          attention: {
            kind: "human_test",
            code: "human_test_required",
            summary: "等待测试人员验收预览环境",
            next_action: "进入预览提交结论",
          },
        }),
      ];
      const closedTasks: TaskSummaryItem[] = [
        createSampleTaskSummary({
          task_id: "task-c1",
          title: "修复优惠券过期时间计算",
          state: "completed",
          stage: "done",
          changed_files_count: 1,
          lines_added: 18,
          lines_removed: 5,
        }),
      ];

      function ControlledSidebar() {
        const [closedExpanded, setClosedExpanded] = useState(false);
        return (
          <TaskThreadSidebar
            {...createSidebarBaseProps(hub)}
            activeTasks={activeTasks}
            closedTasks={closedExpanded ? closedTasks : []}
            closedTotalCount={3}
            closedExpanded={closedExpanded}
            onToggleClosedExpanded={() => {
              onToggleClosedSpy();
              setClosedExpanded(v => !v);
            }}
          />
        );
      }

      const { container } = render(<ControlledSidebar />);

      // 进行中任务 1：标题、脉动状态点、+128 -34、2 运行子 Agent 计数
      const row1 = screen.getByRole("button", { name: /^重构结算并发锁/ });
      expect(row1).toHaveAttribute("aria-current", "true");
      expect(row1.querySelector(".ch-ws-dot.info.pulse")).not.toBeNull();
      expect(within(row1).getByText("自动开发中")).toBeInTheDocument();
      expect(within(row1).getByText("+128")).toBeInTheDocument();
      expect(within(row1).getByText("-34")).toBeInTheDocument();
      expect(within(row1).getByTitle("4 个文件改动")).toBeInTheDocument();
      const subagentPill = within(row1).getByTitle("2 个运行中 / 共 3 个子 Agent");
      expect(subagentPill).toHaveClass("active");
      expect(subagentPill).toHaveTextContent("2 运行");

      // 进行中任务 2：warn 状态点与 attention 提醒
      const row2 = screen.getByRole("button", { name: /^新增退款对账导出/ });
      expect(row2.querySelector(".ch-ws-dot.warn")).not.toBeNull();
      expect(row2).toHaveAttribute("title", "新增退款对账导出 · 等待测试人员验收预览环境");
      expect(within(row2).getByText("等待人工测试")).toHaveClass("warn");

      // 已收尾分组默认折叠，不展示已收尾任务
      const closedToggle = screen.getByRole("button", { name: "已收尾（3）" });
      expect(closedToggle).toHaveAttribute("aria-expanded", "false");
      expect(screen.queryByRole("button", { name: /^修复优惠券过期时间计算/ })).not.toBeInTheDocument();

      // 点击展开后触发按需加载回调并展示已收尾任务
      await user.click(closedToggle);
      expect(onToggleClosedSpy).toHaveBeenCalledTimes(1);
      expect(closedToggle).toHaveAttribute("aria-expanded", "true");
      const closedRow = screen.getByRole("button", { name: /^修复优惠券过期时间计算/ });
      expect(closedRow).toHaveClass("is-closed");
      expect(within(closedRow).getByText("已完成")).toBeInTheDocument();
      expect(container.querySelector(".ch-ws-group-count")).toHaveTextContent("2");
    });

    it("支持搜索框输入、清空与 ArrowDown / ArrowUp 键盘切换任务", async () => {
      const user = userEvent.setup();
      const hub = createMockHub();
      const onSearchChangeSpy = vi.fn();
      const onSelectTaskSpy = vi.fn();

      const tasks: TaskSummaryItem[] = [
        createSampleTaskSummary({ task_id: "task-1", title: "订单导出接口" }),
        createSampleTaskSummary({ task_id: "task-2", title: "支付回调签名核验" }),
        createSampleTaskSummary({ task_id: "task-3", title: "库存扣减重试队列" }),
      ];

      function SearchableSidebar() {
        const [search, setSearch] = useState("");
        const [selectedTaskId, setSelectedTaskId] = useState("task-1");
        const trimmed = search.trim();
        const filtered = trimmed ? tasks.filter(t => t.title.includes(trimmed)) : tasks;

        return (
          <TaskThreadSidebar
            {...createSidebarBaseProps(hub)}
            selectedTaskId={selectedTaskId}
            search={search}
            isSearching={Boolean(trimmed)}
            activeTasks={filtered}
            onSearchChange={next => {
              onSearchChangeSpy(next);
              setSearch(next);
            }}
            onSelectTask={id => {
              onSelectTaskSpy(id);
              setSelectedTaskId(id);
            }}
          />
        );
      }

      render(<SearchableSidebar />);

      const searchInput = screen.getByLabelText("搜索任务");
      expect(screen.queryByRole("button", { name: "清空搜索" })).not.toBeInTheDocument();

      // 输入关键词过滤
      await user.type(searchInput, "支付");
      expect(onSearchChangeSpy).toHaveBeenLastCalledWith("支付");
      expect(screen.getByRole("button", { name: /^支付回调签名核验/ })).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /^订单导出接口/ })).not.toBeInTheDocument();

      // 点击清空搜索按钮恢复全部任务
      await user.click(screen.getByRole("button", { name: "清空搜索" }));
      expect(onSearchChangeSpy).toHaveBeenLastCalledWith("");
      expect(searchInput).toHaveValue("");
      expect(screen.queryByRole("button", { name: "清空搜索" })).not.toBeInTheDocument();

      // 在搜索框按 ArrowDown 聚焦并选中当前任务，随后用 ArrowDown / ArrowUp 上下切换
      fireEvent.keyDown(searchInput, { key: "ArrowDown" });
      expect(onSelectTaskSpy).toHaveBeenLastCalledWith("task-1");
      const row1 = screen.getByRole("button", { name: /^订单导出接口/ });
      expect(row1).toHaveFocus();

      fireEvent.keyDown(row1, { key: "ArrowDown" });
      expect(onSelectTaskSpy).toHaveBeenLastCalledWith("task-2");
      const row2 = screen.getByRole("button", { name: /^支付回调签名核验/ });
      expect(row2).toHaveFocus();

      fireEvent.keyDown(row2, { key: "ArrowDown" });
      expect(onSelectTaskSpy).toHaveBeenLastCalledWith("task-3");
      const row3 = screen.getByRole("button", { name: /^库存扣减重试队列/ });
      expect(row3).toHaveFocus();

      fireEvent.keyDown(row3, { key: "ArrowUp" });
      expect(onSelectTaskSpy).toHaveBeenLastCalledWith("task-2");
      expect(row2).toHaveFocus();
    });

    it("折叠为 56px 窄态保留导航图标与新建按钮，展开态底部导航点击正常触发回调", async () => {
      const user = userEvent.setup();
      const hub = createMockHub();
      const baseProps = createSidebarBaseProps(hub);

      const { rerender } = render(<TaskThreadSidebar {...baseProps} collapsed={false} />);

      // 展开态底部四项功能导航与角标
      const bottomNav = screen.getByRole("navigation", { name: "功能模块导航" });
      await user.click(within(bottomNav).getByRole("button", { name: /工作台/ }));
      await user.click(within(bottomNav).getByRole("button", { name: /发布与环境/ }));
      await user.click(within(bottomNav).getByRole("button", { name: /故障/ }));
      await user.click(within(bottomNav).getByRole("button", { name: /设置/ }));

      expect(baseProps.onSelectPage.mock.calls).toEqual([
        ["inbox"],
        ["deploy"],
        ["incidents"],
        ["settings"],
      ]);

      baseProps.onSelectPage.mockClear();

      // 切换为 56px 窄态（is-collapsed）
      rerender(<TaskThreadSidebar {...baseProps} collapsed />);

      const aside = screen.getByLabelText("任务与导航");
      expect(aside).toHaveClass("ch-ws-sidebar", "is-collapsed");
      expect(screen.queryByRole("region", { name: "任务列表" })).not.toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: "新建任务" }));
      expect(baseProps.onNewTask).toHaveBeenCalledTimes(1);

      await user.click(screen.getByRole("button", { name: "搜索任务" }));
      expect(baseProps.onExpandAndSearch).toHaveBeenCalledTimes(1);

      await user.click(screen.getByRole("button", { name: "任务对话工作台" }));
      await user.click(screen.getByRole("button", { name: "工作台" }));
      await user.click(screen.getByRole("button", { name: "发布与环境" }));
      await user.click(screen.getByRole("button", { name: "故障" }));
      await user.click(screen.getByRole("button", { name: "设置" }));

      expect(baseProps.onSelectPage.mock.calls).toEqual([
        ["tasks"],
        ["inbox"],
        ["deploy"],
        ["incidents"],
        ["settings"],
      ]);
    });

    it("右键菜单支持置顶与取消置顶、展示图钉图标并受 task.command 权限控制", async () => {
      const user = userEvent.setup();
      const command = vi.fn<Hub["command"]>(async (_route, body) => ({
        ok: true,
        receipt: {
          command_id: "cmd-pin-01",
          idempotency_key: "idem-pin-01",
          status: 200,
          result: {
            version: Number((body as { expected_version?: number }).expected_version ?? 5) + 1,
          },
        },
      }));
      const hub = createMockHub({ command });
      const onRefreshTasks = vi.fn();

      function PinHarness() {
        const [items, setItems] = useState<TaskSummaryItem[]>([
          createSampleTaskSummary({
            task_id: "task-a1",
            title: "重构结算并发锁",
            version: 5,
            pinned: false,
            pinned_at: null,
          }),
        ]);
        return (
          <TaskThreadSidebar
            {...createSidebarBaseProps(hub)}
            activeTasks={items}
            onRefreshTasks={onRefreshTasks}
            onTaskUpdated={updated => {
              setItems(prev => prev.map(item => (item.task_id === updated.task_id ? updated : item)));
            }}
          />
        );
      }

      render(<PinHarness />);

      const taskRow = screen.getByRole("button", { name: /^重构结算并发锁/ });
      expect(taskRow).not.toHaveClass("is-pinned");
      expect(within(taskRow).queryByLabelText("已置顶")).not.toBeInTheDocument();

      // 右键打开菜单，顶部包含「置顶任务」与「修改标题」
      fireEvent.contextMenu(taskRow);
      const menu = screen.getByRole("menu", { name: "任务快捷操作：重构结算并发锁" });
      const menuItems = within(menu).getAllByRole("menuitem");
      expect(menuItems[0]).toHaveTextContent("置顶任务");
      expect(menuItems[1]).toHaveTextContent("修改标题");

      // 点击「置顶任务」发送 PATCH /api/tasks/task-a1
      await user.click(menuItems[0]);

      await waitFor(() => {
        expect(command).toHaveBeenCalledWith(
          "/api/tasks/task-a1",
          { expected_version: 5, pinned: true },
          "PATCH",
          expect.objectContaining({ lockKey: "task:task-a1:metadata" }),
        );
      });
      expect(onRefreshTasks).toHaveBeenCalledTimes(1);

      // 已置顶任务展示实心图钉图标与 is-pinned 样式
      const pinnedRow = screen.getByRole("button", { name: /^重构结算并发锁/ });
      expect(pinnedRow).toHaveClass("is-pinned");
      const pinIndicator = within(pinnedRow).getByLabelText("已置顶");
      expect(pinIndicator).toHaveAttribute("title", "已置顶");
      expect(pinIndicator.querySelector('path[fill="currentColor"]')).not.toBeNull();

      // 再次右键菜单变为「取消置顶」，点击后发送 pinned: false
      fireEvent.contextMenu(pinnedRow);
      const unpinMenu = screen.getByRole("menu", { name: "任务快捷操作：重构结算并发锁" });
      const unpinItem = within(unpinMenu).getByRole("menuitem", { name: "取消置顶" });
      await user.click(unpinItem);

      await waitFor(() => {
        expect(command).toHaveBeenLastCalledWith(
          "/api/tasks/task-a1",
          { expected_version: 6, pinned: false },
          "PATCH",
          expect.objectContaining({ lockKey: "task:task-a1:metadata" }),
        );
      });
      expect(screen.getByRole("button", { name: /^重构结算并发锁/ })).not.toHaveClass("is-pinned");

      // 缺少 task.command 权限时置顶与修改标题禁用
      const readOnlyHub = createMockHub({
        availableActions: ["resource.read", "operation.query"],
      });
      const readOnlyView = render(
        <TaskThreadSidebar
          {...createSidebarBaseProps(readOnlyHub)}
          activeTasks={[createSampleTaskSummary({ task_id: "task-ro", title: "只读成员任务" })]}
        />,
      );
      fireEvent.contextMenu(within(readOnlyView.container).getByRole("button", { name: /^只读成员任务/ }));
      const roMenu = screen.getByRole("menu", { name: "任务快捷操作：只读成员任务" });
      expect(within(roMenu).getByRole("menuitem", { name: "置顶任务" })).toBeDisabled();
      expect(within(roMenu).getByRole("menuitem", { name: "修改标题" })).toBeDisabled();
    });

    it("右键修改标题原地进入行内编辑态，支持 Enter 保存、Escape 取消及空标题与服务端错误提示", async () => {
      const user = userEvent.setup();
      const command = vi.fn<Hub["command"]>()
        .mockResolvedValueOnce({
          ok: false,
          error: "resource_revision_conflict",
        })
        .mockResolvedValueOnce({
          ok: true,
          receipt: {
            command_id: "cmd-rename-01",
            idempotency_key: "idem-rename-01",
            status: 200,
            result: { version: 6 },
          },
        });
      const hub = createMockHub({ command });
      const onRefreshTasks = vi.fn();

      function RenameHarness() {
        const [items, setItems] = useState<TaskSummaryItem[]>([
          createSampleTaskSummary({
            task_id: "task-r1",
            title: "原始结算标题",
            version: 5,
          }),
        ]);
        return (
          <TaskThreadSidebar
            {...createSidebarBaseProps(hub)}
            selectedTaskId="task-r1"
            activeTasks={items}
            onRefreshTasks={onRefreshTasks}
            onTaskUpdated={updated => {
              setItems(prev => prev.map(item => (item.task_id === updated.task_id ? updated : item)));
            }}
          />
        );
      }

      render(<RenameHarness />);

      // 1. 右键进入行内编辑态，输入框自动聚焦并全选当前标题；按 Escape 退出不发请求
      fireEvent.contextMenu(screen.getByRole("button", { name: /^原始结算标题/ }));
      await user.click(screen.getByRole("menuitem", { name: "修改标题" }));

      const firstInput = screen.getByLabelText("编辑任务标题") as HTMLInputElement;
      expect(firstInput).toHaveFocus();
      expect(firstInput).toHaveValue("原始结算标题");
      expect(firstInput.selectionStart).toBe(0);
      expect(firstInput.selectionEnd).toBe("原始结算标题".length);

      await user.clear(firstInput);
      await user.type(firstInput, "临时未保存标题{Escape}");
      expect(screen.queryByLabelText("编辑任务标题")).not.toBeInTheDocument();
      expect(command).not.toHaveBeenCalled();
      expect(screen.getByRole("button", { name: /^原始结算标题/ })).toBeInTheDocument();

      // 2. 再次进入行内编辑态：空标题按 Enter 提示中文错误且不发请求
      fireEvent.contextMenu(screen.getByRole("button", { name: /^原始结算标题/ }));
      await user.click(screen.getByRole("menuitem", { name: "修改标题" }));
      const secondInput = screen.getByLabelText("编辑任务标题");
      await user.clear(secondInput);
      await user.type(secondInput, "   {Enter}");
      expect(screen.getByRole("alert")).toHaveTextContent("标题不能为空");
      expect(command).not.toHaveBeenCalled();

      // 3. 输入新标题按 Enter：首次模拟冲突报错，在行下方克制展示中文错误提示
      await user.clear(secondInput);
      await user.type(secondInput, "  重构结算幂等锁  {Enter}");
      await waitFor(() => {
        expect(command).toHaveBeenCalledTimes(1);
      });
      expect(command).toHaveBeenNthCalledWith(
        1,
        "/api/tasks/task-r1",
        { expected_version: 5, title: "重构结算幂等锁" },
        "PATCH",
        expect.objectContaining({ lockKey: "task:task-r1:metadata" }),
      );
      expect(await screen.findByRole("alert")).toHaveTextContent("任务已被更新，请刷新后重试");
      expect(screen.getByLabelText("编辑任务标题")).toBeInTheDocument();

      // 4. 再次按 Enter 提交成功，退出编辑态并刷新列表
      fireEvent.keyDown(screen.getByLabelText("编辑任务标题"), { key: "Enter" });
      await waitFor(() => {
        expect(command).toHaveBeenCalledTimes(2);
      });
      expect(screen.queryByLabelText("编辑任务标题")).not.toBeInTheDocument();
      expect(onRefreshTasks).toHaveBeenCalledTimes(1);
      expect(screen.getByRole("button", { name: /^重构结算幂等锁/ })).toBeInTheDocument();
    });

    it("已收尾任务同样支持右键置顶与原地修改标题", async () => {
      const user = userEvent.setup();
      const command = vi.fn<Hub["command"]>(async (_route, body) => ({
        ok: true,
        receipt: {
          command_id: "cmd-closed-meta",
          idempotency_key: "idem-closed-meta",
          status: 200,
          result: {
            version: Number((body as { expected_version?: number }).expected_version ?? 7) + 1,
          },
        },
      }));
      const hub = createMockHub({ command });
      const onRefreshTasks = vi.fn();

      function ClosedMetaHarness() {
        const [closedItems, setClosedItems] = useState<TaskSummaryItem[]>([
          createSampleTaskSummary({
            task_id: "task-c1",
            title: "历史优惠券修复",
            state: "completed",
            stage: "done",
            version: 7,
            pinned: false,
            pinned_at: null,
          }),
        ]);
        return (
          <TaskThreadSidebar
            {...createSidebarBaseProps(hub)}
            closedTasks={closedItems}
            closedTotalCount={1}
            closedExpanded
            onRefreshTasks={onRefreshTasks}
            onTaskUpdated={updated => {
              setClosedItems(prev => prev.map(item => (item.task_id === updated.task_id ? updated : item)));
            }}
          />
        );
      }

      render(<ClosedMetaHarness />);

      const closedRow = screen.getByRole("button", { name: /^历史优惠券修复/ });
      fireEvent.contextMenu(closedRow);
      const closedMenu = screen.getByRole("menu", { name: "任务快捷操作：历史优惠券修复" });
      expect(within(closedMenu).getByRole("menuitem", { name: "置顶任务" })).toBeEnabled();
      expect(within(closedMenu).getByRole("menuitem", { name: "修改标题" })).toBeEnabled();
      expect(within(closedMenu).queryByRole("menuitem", { name: "暂停任务" })).not.toBeInTheDocument();

      // 已收尾任务置顶
      await user.click(within(closedMenu).getByRole("menuitem", { name: "置顶任务" }));
      await waitFor(() => {
        expect(command).toHaveBeenCalledWith(
          "/api/tasks/task-c1",
          { expected_version: 7, pinned: true },
          "PATCH",
          expect.any(Object),
        );
      });
      expect(within(screen.getByRole("button", { name: /^历史优惠券修复/ })).getByLabelText("已置顶")).toBeInTheDocument();

      // 已收尾任务点击修改标题并通过确认按钮保存
      fireEvent.contextMenu(screen.getByRole("button", { name: /^历史优惠券修复/ }));
      await user.click(screen.getByRole("menuitem", { name: "修改标题" }));
      const renameInput = screen.getByLabelText("编辑任务标题");
      await user.clear(renameInput);
      await user.type(renameInput, "归档：优惠券过期修复");
      await user.click(screen.getByRole("button", { name: "保存标题" }));

      await waitFor(() => {
        expect(command).toHaveBeenLastCalledWith(
          "/api/tasks/task-c1",
          { expected_version: 8, title: "归档：优惠券过期修复" },
          "PATCH",
          expect.any(Object),
        );
      });
      expect(onRefreshTasks).toHaveBeenCalledTimes(2);
      expect(screen.getByRole("button", { name: /^归档：优惠券过期修复/ })).toBeInTheDocument();
    });
  });

  describe("3. 右侧检查器面板（TaskContextRail）与专家模式", () => {
    it("完整展示 6 组语义卡片与双色预算进度条，并在费用缺失时显示「待核对」", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const hub = createMockHub();
      const task = createSampleTask({
        stage: "verifying",
        attention: {
          kind: "human_test",
          code: "human_test_required",
          summary: "预览环境已就绪，等待人工验收确认",
          next_action: "进入隔离预览并提交结论",
        },
      });
      const summaryItem = createSampleTaskSummary({
        source_branch: "refs/heads/feat/checkout-lock",
        target_branch: "refs/heads/main",
        changed_files_count: 6,
        lines_added: 240,
        lines_removed: 58,
        subagent_count: 3,
        active_subagent_count: 2,
      });
      const agent = createSampleAgentSummary();
      const mergeView: TaskMergeQueueView = {
        entries: [createSampleMergeEntry({ state: "awaiting_evidence" })],
        candidates: [],
        selected_report_id: null,
        selected_build_operation_id: null,
        has_more_entries: false,
        has_more_candidates: false,
      };
      const reports = [createSampleVerificationItem({ passed_count: 8, failed_count: 1 })];
      const reworkIssues = [
        createSampleReworkIssue({ issue_id: "iss-1", severity: "blocking", state: "open" }),
        createSampleReworkIssue({ issue_id: "iss-2", severity: "advisory", state: "open" }),
      ];
      const humanTests = [createSampleHumanTestSession({ state: "awaiting_human" })];
      const delivery = createSampleDelivery({ release_id: "rel-01" });

      const callbacks = {
        onCloseOverlay: vi.fn(),
        onStartTask: vi.fn(),
        onPauseOrResume: vi.fn(),
        onOpenCancel: vi.fn(),
        onOpenDelete: vi.fn(),
        onOpenDiff: vi.fn(),
        onOpenTakeover: vi.fn(),
        onOpenVerification: vi.fn(),
        onOpenHumanTest: vi.fn(),
        onOpenCompletionReport: vi.fn(),
        onOpenRework: vi.fn(),
        onRefreshAgent: vi.fn(),
      };

      const { rerender } = render(
        <UxModeProvider>
          <TaskContextRail
            hub={hub}
            task={task}
            summaryItem={summaryItem}
            agent={agent}
            activeSession={agent.sessions[0]}
            liveMetrics={{
              context_tokens: 120000,
              context_window_tokens: 200000,
              output_tps: 46.8,
            }}
            mergeView={mergeView}
            reports={reports}
            reworkIssues={reworkIssues}
            humanTests={humanTests}
            delivery={delivery}
            collapsed={false}
            isOverlay={false}
            starting={false}
            toggling={false}
            canOpenDiff
            nav={nav}
            {...callbacks}
          />
        </UxModeProvider>,
      );

      // 1. 状态与控制卡 + attention 提醒条
      const statusCard = screen.getByRole("region", { name: "任务状态与控制" });
      expect(within(statusCard).getByText("重构结算并发锁")).toBeInTheDocument();
      expect(within(statusCard).getByText("等待人工测试")).toBeInTheDocument();
      expect(within(statusCard).getByText("预览环境已就绪，等待人工验收确认")).toBeInTheDocument();
      expect(within(statusCard).getByText("建议：进入隔离预览并提交结论")).toBeInTheDocument();
      await user.click(within(statusCard).getByRole("button", { name: "去提交人工测试" }));
      expect(callbacks.onOpenHumanTest).toHaveBeenCalledTimes(1);

      // 2. 代码改动与工作区卡
      const diffCard = screen.getByRole("region", { name: "代码改动与工作区" });
      expect(within(diffCard).getByText("6 个文件")).toBeInTheDocument();
      expect(within(diffCard).getByText("+240")).toBeInTheDocument();
      expect(within(diffCard).getByText("-58")).toBeInTheDocument();
      await user.click(within(diffCard).getByRole("button", { name: "查看全部 Diff" }));
      expect(callbacks.onOpenDiff).toHaveBeenCalledTimes(1);
      await user.click(within(diffCard).getByRole("button", { name: "人工接管" }));
      expect(callbacks.onOpenTakeover).toHaveBeenCalledTimes(1);

      // 3. 分支与合入队列卡
      const branchCard = screen.getByRole("region", { name: "分支与合入" });
      expect(within(branchCard).getByText("feat/checkout-lock")).toBeInTheDocument();
      expect(within(branchCard).getByText("main")).toBeInTheDocument();
      expect(within(branchCard).getByText("等待验收")).toBeInTheDocument();
      await user.click(within(branchCard).getByRole("button", { name: /查看合并队列/ }));
      expect(nav.openMergeQueue).toHaveBeenCalledWith("mq-01", "task-01");

      // 4. 交付、验收与人测进度卡（4 步进度条 + 各快捷入口）
      const deliveryCard = screen.getByRole("region", { name: "交付、验收与人测进度" });
      const pipeline = within(deliveryCard).getByRole("list", { name: "四阶段进度" });
      const stepLabels = within(pipeline).getAllByRole("listitem").map(el => el.textContent?.replace(/^\d+/, ""));
      expect(stepLabels).toEqual(["开发", "验收", "合入", "发布"]);

      expect(within(deliveryCard).getByText("8 通过 / 1 失败")).toBeInTheDocument();
      await user.click(within(deliveryCard).getByRole("button", { name: /正式验收报告/ }));
      expect(callbacks.onOpenVerification).toHaveBeenCalledWith("rep-01");

      await user.click(within(deliveryCard).getByRole("button", { name: /人工测试/ }));
      expect(callbacks.onOpenHumanTest).toHaveBeenCalledTimes(2);

      expect(within(deliveryCard).getByText("2 待修")).toBeInTheDocument();
      await user.click(within(deliveryCard).getByRole("button", { name: /返工与审查问题/ }));
      expect(callbacks.onOpenRework).toHaveBeenCalledTimes(1);

      expect(within(deliveryCard).getByText("已生成 Release")).toBeInTheDocument();
      await user.click(within(deliveryCard).getByRole("button", { name: /关联交付进度/ }));
      expect(nav.openDelivery).toHaveBeenCalledWith("deliv-01");

      // 5. 上下文与用量卡（当前上下文窗口、会话累计消耗、累计缓存命中、最新生成速度与并发子 Agent）
      const ctxCard = screen.getByRole("region", { name: "上下文与用量" });
      expect(within(ctxCard).getByText("120k / 200k (60%)")).toBeInTheDocument();
      expect(within(ctxCard).getByRole("progressbar", { name: "当前会话上下文占用比例" })).toHaveAttribute(
        "aria-valuenow",
        "60",
      );
      expect(within(ctxCard).getByText("256k")).toBeInTheDocument();
      expect(within(ctxCard).getByText("入 240k · 出 16k")).toBeInTheDocument();
      expect(within(ctxCard).getByText("50%")).toBeInTheDocument();
      expect(within(ctxCard).getByText("命中 120k · 写 5k")).toBeInTheDocument();
      expect(within(ctxCard).getByText("46.8 tok/s")).toBeInTheDocument();
      expect(within(ctxCard).getByText("2 / 3")).toBeInTheDocument();

      // 6. 预算与费用双色进度条（区分计算费用、待核对预留与外部账单）
      const budgetCard = screen.getByRole("region", { name: "预算与费用" });
      expect(within(budgetCard).getByText("剩 16.00 / 20.00 USD")).toBeInTheDocument();
      const dualTrack = within(budgetCard).getByRole("progressbar", { name: "预算使用占比" });
      expect(dualTrack).toHaveAttribute("aria-valuenow", "20");
      expect(dualTrack.querySelector(".ch-budget-dual-known")).toHaveStyle({ width: "16%" });
      expect(dualTrack.querySelector(".ch-budget-dual-reserved")).toHaveStyle({ width: "4%" });
      expect(within(budgetCard).getByText("3.20 USD")).toBeInTheDocument();
      expect(within(budgetCard).getByText("0.80 USD（1 笔）")).toBeInTheDocument();
      expect(within(budgetCard).getByText("3.15 USD")).toBeInTheDocument();

      // 缺失计算费用与外部账单时显示「待核对」
      const missingCostAgent = createSampleAgentSummary({
        budget: {
          currency: "USD",
          budget_limit: "20.00",
          known_calculated_cost: null,
          known_billed_cost: null,
          effective_budget_cost: "1.50",
          remaining_budget: "18.50",
          unknown_request_count: 2,
          unknown_reserved_cost: "1.50",
        },
      });
      rerender(
        <UxModeProvider>
          <TaskContextRail
            hub={hub}
            task={task}
            summaryItem={summaryItem}
            agent={missingCostAgent}
            activeSession={missingCostAgent.sessions[0]}
            mergeView={mergeView}
            reports={reports}
            reworkIssues={reworkIssues}
            humanTests={humanTests}
            delivery={delivery}
            collapsed={false}
            isOverlay={false}
            starting={false}
            toggling={false}
            canOpenDiff
            nav={nav}
            {...callbacks}
          />
        </UxModeProvider>,
      );

      const updatedBudgetCard = screen.getByRole("region", { name: "预算与费用" });
      const pendingChecks = within(updatedBudgetCard).getAllByText("待核对");
      expect(pendingChecks).toHaveLength(2);
      expect(within(updatedBudgetCard).getByText("1.50 USD（2 笔）")).toBeInTheDocument();
    });

    it("切换到专家模式（UxModeProvider）后可展开底层 Run 列表并查询单次 Run 的请求明细与 operation_ids", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const runDetail = createSampleRunDetail();
      const query = vi.fn(async (route: string) => {
        if (route === "/api/tasks/task-01/agent-runs/run-primary-01") return runDetail;
        if (route.endsWith("/resource-reservations")) return [];
        throw new Error(`未预期的查询路由：${route}`);
      }) as unknown as Hub["query"];
      const hub = createMockHub({ query });
      const task = createSampleTask();
      const agent = createSampleAgentSummary();

      function ModeSwitchHarness() {
        const { isExpert, setMode } = useUxMode();
        return (
          <>
            <button type="button" onClick={() => setMode(isExpert ? "standard" : "expert")}>
              切换视图模式
            </button>
            <TaskContextRail
              hub={hub}
              task={task}
              summaryItem={createSampleTaskSummary()}
              agent={agent}
              activeSession={agent.sessions[0]}
              mergeView={null}
              reports={[]}
              reworkIssues={[]}
              humanTests={[]}
              collapsed={false}
              isOverlay={false}
              starting={false}
              toggling={false}
              canOpenDiff
              nav={nav}
              onCloseOverlay={vi.fn()}
              onStartTask={vi.fn()}
              onPauseOrResume={vi.fn()}
              onOpenCancel={vi.fn()}
              onOpenDelete={vi.fn()}
              onOpenDiff={vi.fn()}
              onOpenTakeover={vi.fn()}
              onOpenVerification={vi.fn()}
              onOpenHumanTest={vi.fn()}
              onOpenCompletionReport={vi.fn()}
              onOpenRework={vi.fn()}
              onRefreshAgent={vi.fn()}
            />
          </>
        );
      }

      render(
        <UxModeProvider>
          <ModeSwitchHarness />
        </UxModeProvider>,
      );

      // 日常视图下隐藏专家运维明细
      expect(screen.queryByText("专家运维明细（Run · 专员 · 资源）")).not.toBeInTheDocument();

      // 切换至专家模式
      await user.click(screen.getByRole("button", { name: "切换视图模式" }));
      expect(screen.getByText("v5 · 控制 r2 · 输入 r1")).toBeInTheDocument();

      const summaryEl = screen.getByText("专家运维明细（Run · 专员 · 资源）");
      await user.click(summaryEl);

      // 默认展示当前会话 Run，支持切换到「全部会话」查看子会话 Run
      expect(await screen.findByText("底层执行 Run（1）")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "全部会话" }));
      expect(screen.getByText("底层执行 Run（2）")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "当前会话" }));
      expect(screen.getByText("底层执行 Run（1）")).toBeInTheDocument();

      // 点击 Run 查询单次请求明细与 operation_ids
      await user.click(screen.getByRole("button", { name: /主开发会话 · 2 次请求/ }));

      await waitFor(() => {
        expect(query).toHaveBeenCalledWith(
          "/api/tasks/task-01/agent-runs/run-primary-01",
          expect.any(Function),
        );
      });

      expect(await screen.findByText("模型 HTTP 请求（2）")).toBeInTheDocument();
      expect(screen.getByText("#1 gpt-5.4")).toBeInTheDocument();
      expect(screen.getByText("#2 gpt-5.4")).toBeInTheDocument();
      expect(screen.getByText("1.4s")).toBeInTheDocument();
      expect(screen.getByText("12k / 800")).toBeInTheDocument();
      expect(screen.getByText("6k")).toBeInTheDocument();
      expect(screen.getAllByText("0.18 USD").length).toBeGreaterThanOrEqual(2);

      // 展示并支持跳转关联 operation_ids
      expect(screen.getByText("关联操作 ID（2）")).toBeInTheDocument();
      const op1Chip = screen.getByTitle("op-ws-edit-001");
      expect(screen.getByTitle("op-test-run-002")).toBeInTheDocument();

      await user.click(within(op1Chip).getByTitle("打开操作核对抽屉"));
      expect(nav.openOperation).toHaveBeenCalledWith({
        operationId: "op-ws-edit-001",
        autoQuery: true,
      });
    });

    it("会话关系卡片紧跟状态与控制下方，准确区分运行中与折叠的历史子 Agent，无子 Agent 时隐藏", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const hub = createMockHub();
      const onOpenSubagent = vi.fn();
      const fixedNow = () => Date.parse("2026-12-29T02:00:00Z");

      const mixedAgent = createSampleAgentSummary({
        sessions: [
          createSampleSessionSummary({
            session_id: "sess-main-01",
            session_kind: "primary",
            parent_session_id: null,
            title: "主开发会话",
          }),
          createSampleSessionSummary({
            session_id: "sess-sub-run",
            parent_session_id: "sess-main-01",
            session_kind: "subagent_write",
            title: "补齐支付单测",
            state: "running",
            last_activity_at: "2026-12-29T01:59:00Z",
            runs: [
              {
                run_id: "run-sub-run",
                state: "running",
                request_count: 1,
                reserved_cost: "0.10",
                created_at: "2026-12-29T01:58:50Z",
                started_at: "2026-12-29T01:58:55Z",
                deadline_at: null,
                tool_protocol_revision: "named-subagent-write-r1",
                reason_code: null,
                handoff_summary: null,
                work_item_id: "wi-main-01",
                work_item_revision: 2,
              },
            ],
          }),
          createSampleSessionSummary({
            session_id: "sess-sub-ext",
            parent_session_id: "sess-main-01",
            session_kind: "subagent_readonly",
            title: "排查索引执行计划",
            state: "waiting_external",
            last_activity_at: "2026-12-29T01:59:45Z",
            runs: [],
          }),
          createSampleSessionSummary({
            session_id: "sess-sub-done",
            parent_session_id: "sess-main-01",
            session_kind: "subagent_readonly",
            title: "检查错误码文档",
            state: "completed",
            last_activity_at: "2026-12-29T01:55:00Z",
            runs: [],
          }),
          createSampleSessionSummary({
            session_id: "sess-sub-wait",
            parent_session_id: "sess-main-01",
            session_kind: "subagent_write",
            title: "修复回调幂等测试",
            state: "waiting_input",
            last_activity_at: "2026-12-29T01:50:00Z",
            runs: [],
          }),
        ],
      });

      const baseRailProps = {
        hub,
        task: createSampleTask(),
        summaryItem: createSampleTaskSummary(),
        mergeView: null,
        reports: [],
        reworkIssues: [],
        humanTests: [],
        collapsed: false,
        isOverlay: false,
        starting: false,
        toggling: false,
        canOpenDiff: true,
        nav,
        onCloseOverlay: vi.fn(),
        onStartTask: vi.fn(),
        onPauseOrResume: vi.fn(),
        onOpenCancel: vi.fn(),
        onOpenDelete: vi.fn(),
        onOpenDiff: vi.fn(),
        onOpenTakeover: vi.fn(),
        onOpenVerification: vi.fn(),
        onOpenHumanTest: vi.fn(),
        onOpenCompletionReport: vi.fn(),
        onOpenRework: vi.fn(),
        onRefreshAgent: vi.fn(),
        onOpenSubagent,
      };

      const { rerender } = render(
        <HubClock value={fixedNow}>
          <UxModeProvider>
            <TaskContextRail
              {...baseRailProps}
              agent={mixedAgent}
              activeSession={mixedAgent.sessions[0]}
            />
          </UxModeProvider>
        </HubClock>,
      );

      // 验证「会话关系」紧跟「任务状态与控制」之后，位于「代码改动与工作区」之前
      const rail = screen.getByLabelText("任务检查器");
      const regionLabels = within(rail)
        .getAllByRole("region")
        .map(el => el.getAttribute("aria-label"));
      expect(regionLabels.slice(0, 3)).toEqual(["任务状态与控制", "会话关系", "代码改动与工作区"]);

      // 标题行展示运行中计数，直接列出运行中/活跃子 Agent 与相对时长
      const relCard = screen.getByRole("region", { name: "会话关系" });
      expect(within(relCard).getByText("会话关系 · 2 个运行中")).toBeInTheDocument();

      const activeList = within(relCard).getByRole("list", { name: "运行中的子 Agent" });
      expect(within(activeList).getByText("补齐支付单测")).toBeInTheDocument();
      expect(within(activeList).getByText("1 分钟")).toBeInTheDocument();
      expect(within(activeList).getByText("排查索引执行计划")).toBeInTheDocument();
      expect(within(activeList).getByText("刚刚")).toBeInTheDocument();

      // 历史子 Agent 默认收拢在折叠行内
      const prevToggle = within(relCard).getByRole("button", { name: /之前的子 Agent/ });
      expect(prevToggle).toHaveAttribute("aria-expanded", "false");
      expect(within(prevToggle).getByText("2")).toBeInTheDocument();
      expect(within(relCard).queryByText("检查错误码文档")).not.toBeInTheDocument();
      expect(within(relCard).queryByText("修复回调幂等测试")).not.toBeInTheDocument();

      // 点击运行中子 Agent 行触发打开侧边栏
      await user.click(within(activeList).getByRole("button", { name: /补齐支付单测/ }));
      expect(onOpenSubagent).toHaveBeenLastCalledWith("sess-sub-run");

      // 展开「之前的子 Agent」并点击历史子 Agent 行
      await user.click(prevToggle);
      expect(prevToggle).toHaveAttribute("aria-expanded", "true");
      const prevList = within(relCard).getByRole("list", { name: "之前的子 Agent" });
      expect(within(prevList).getByText("检查错误码文档")).toBeInTheDocument();
      expect(within(prevList).getByText("5 分钟")).toBeInTheDocument();
      expect(within(prevList).getByText("修复回调幂等测试")).toBeInTheDocument();

      await user.click(within(prevList).getByRole("button", { name: /检查错误码文档/ }));
      expect(onOpenSubagent).toHaveBeenLastCalledWith("sess-sub-done");

      // 无运行中子 Agent 时标题切换为「会话关系 · 共 M 个」
      const allPreviousAgent = createSampleAgentSummary({
        sessions: [
          mixedAgent.sessions[0],
          mixedAgent.sessions[3],
          mixedAgent.sessions[4],
        ],
      });
      rerender(
        <HubClock value={fixedNow}>
          <UxModeProvider>
            <TaskContextRail
              {...baseRailProps}
              agent={allPreviousAgent}
              activeSession={allPreviousAgent.sessions[0]}
            />
          </UxModeProvider>
        </HubClock>,
      );
      const updatedRelCard = screen.getByRole("region", { name: "会话关系" });
      expect(within(updatedRelCard).getByText("会话关系 · 共 2 个")).toBeInTheDocument();
      expect(within(updatedRelCard).queryByRole("list", { name: "运行中的子 Agent" })).not.toBeInTheDocument();

      // 无任何子 Agent 时不渲染「会话关系」卡片
      const primaryOnlyAgent = createSampleAgentSummary({
        sessions: [mixedAgent.sessions[0]],
      });
      rerender(
        <HubClock value={fixedNow}>
          <UxModeProvider>
            <TaskContextRail
              {...baseRailProps}
              agent={primaryOnlyAgent}
              activeSession={primaryOnlyAgent.sessions[0]}
            />
          </UxModeProvider>
        </HubClock>,
      );
      expect(screen.queryByRole("region", { name: "会话关系" })).not.toBeInTheDocument();
    });
  });

  describe("4. 多轨道切换、三栏主对话整合与顶栏控制（ConversationalWorkspace & ShellHeader）", () => {
    function createWorkspaceQueryMock(task: Task, agent: TaskAgentSummary): Hub["query"] {
      const mainTimeline: AgentSessionTimelinePage = {
        session_id: "sess-main-01",
        task_id: task.task_id,
        next_cursor: 2,
        has_more: false,
        prev_cursor: null,
        has_older: false,
        latest_turn_seq: 2,
        stream_cursor: 10,
        pending_inputs: [],
        items: [
          {
            session_id: "sess-main-01",
            turn_seq: 1,
            run_id: "run-primary-01",
            kind: "assistant_text",
            input_id: null,
            tool_call_id: null,
            child_session_id: null,
            payload: { text: "主会话正在拆分并发锁模块改动" },
            created_at: "2026-12-29T01:41:00Z",
          },
          {
            session_id: "sess-main-01",
            turn_seq: 2,
            run_id: "run-primary-01",
            kind: "subagent_event",
            input_id: null,
            tool_call_id: "tc-spawn-01",
            child_session_id: "sess-sub-01",
            payload: {
              event: "spawned",
              child_session_id: "sess-sub-01",
              title: "补齐支付单测",
              access_mode: "write_isolated",
              state: "running",
              branch: "refs/heads/sub/pay-tests",
            },
            created_at: "2026-12-29T01:42:00Z",
          },
        ],
      };
      const subTimeline: AgentSessionTimelinePage = {
        session_id: "sess-sub-01",
        task_id: task.task_id,
        next_cursor: 1,
        has_more: false,
        prev_cursor: null,
        has_older: false,
        latest_turn_seq: 1,
        stream_cursor: 5,
        pending_inputs: [],
        items: [
          {
            session_id: "sess-sub-01",
            turn_seq: 1,
            run_id: "run-sub-01",
            kind: "assistant_text",
            input_id: null,
            tool_call_id: null,
            child_session_id: null,
            payload: { text: "子 Agent 已补齐 5 条支付边界单测" },
            created_at: "2026-12-29T01:51:00Z",
          },
        ],
      };
      const sub2Timeline: AgentSessionTimelinePage = {
        session_id: "sess-sub-02",
        task_id: task.task_id,
        next_cursor: 1,
        has_more: false,
        prev_cursor: null,
        has_older: false,
        latest_turn_seq: 1,
        stream_cursor: 5,
        pending_inputs: [],
        items: [
          {
            session_id: "sess-sub-02",
            turn_seq: 1,
            run_id: "run-sub-02",
            kind: "assistant_text",
            input_id: null,
            tool_call_id: null,
            child_session_id: null,
            payload: { text: "已完成订单表索引基数核查" },
            created_at: "2026-12-29T01:52:00Z",
          },
        ],
      };
      const sub3Timeline: AgentSessionTimelinePage = {
        session_id: "sess-sub-03",
        task_id: task.task_id,
        next_cursor: 1,
        has_more: false,
        prev_cursor: null,
        has_older: false,
        latest_turn_seq: 1,
        stream_cursor: 5,
        pending_inputs: [],
        items: [
          {
            session_id: "sess-sub-03",
            turn_seq: 1,
            run_id: "run-sub-03",
            kind: "assistant_text",
            input_id: null,
            tool_call_id: null,
            child_session_id: null,
            payload: { text: "错误码文档核对无遗漏" },
            created_at: "2026-12-29T01:53:00Z",
          },
        ],
      };

      const verifications: VerificationListView = { items: [] };
      const rework: TaskReworkView = { task_id: task.task_id, issues: [] };
      const mergeView: TaskMergeQueueView = {
        entries: [],
        candidates: [],
        selected_report_id: null,
        selected_build_operation_id: null,
        has_more_entries: false,
        has_more_candidates: false,
      };

      return vi.fn(async (route: string) => {
        if (route === `/api/tasks/${task.task_id}`) return task;
        if (route === `/api/tasks/${task.task_id}/agent-summary`) return agent;
        if (route === `/api/projects/${task.project_id}/model-configs`) return createSampleModelCatalog();
        if (route === `/api/tasks/${task.task_id}/verifications`) return verifications;
        if (route === `/api/tasks/${task.task_id}/rework`) return rework;
        if (route === `/api/tasks/${task.task_id}/human-tests`) return [] as HumanTestSession[];
        if (route === `/api/tasks/${task.task_id}/merge-queue`) return mergeView;
        if (route.includes("/agent-sessions/sess-main-01/timeline")) return mainTimeline;
        if (route.includes("/agent-sessions/sess-sub-01/timeline")) return subTimeline;
        if (route.includes("/agent-sessions/sess-sub-02/timeline")) return sub2Timeline;
        if (route.includes("/agent-sessions/sess-sub-03/timeline")) return sub3Timeline;
        throw new Error(`未预期的工作台只读路由：${route}`);
      }) as unknown as Hub["query"];
    }

    it("宽屏下点击 SessionTrackBar 子会话会展开独立子 Agent 侧边栏并自动隐藏功能栏，收起侧边栏立即交还主会话实时流", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const task = createSampleTask({ task_id: "task-ws-01", delivery_id: null });
      const agent = createSampleAgentSummary({
        task_id: "task-ws-01",
        sessions: [
          createSampleSessionSummary({
            session_id: "sess-main-01",
            session_kind: "primary",
            parent_session_id: null,
            title: "主开发会话",
          }),
          createSampleSessionSummary({
            session_id: "sess-sub-01",
            session_kind: "subagent_write",
            parent_session_id: "sess-main-01",
            title: "补齐支付单测",
          }),
        ],
      });
      const query = createWorkspaceQueryMock(task, agent);
      const hub = createMockHub({ query });

      function Host() {
        const [inspectorCollapsed, setInspectorCollapsed] = useState(false);
        return (
          <UxModeProvider>
            <ConversationalWorkspace
              hub={hub}
              nav={nav}
              taskId="task-ws-01"
              summaryItem={createSampleTaskSummary({ task_id: "task-ws-01" })}
              creatingMode={false}
              createFocusSignal={0}
              inspectorCollapsed={inspectorCollapsed}
              inspectorIsOverlay={false}
              onTaskCreated={vi.fn()}
              onStartNewTask={vi.fn()}
              onOpenRawDeclaration={vi.fn()}
              onCloseInspectorOverlay={() => setInspectorCollapsed(true)}
              onHideInspector={() => setInspectorCollapsed(true)}
            />
          </UxModeProvider>
        );
      }

      render(<Host />);

      // 主会话时间线、SessionTrackBar 与功能栏（任务检查器）正确渲染
      const mainStage = screen.getByRole("main", { name: "对话工作区" });
      expect(await within(mainStage).findByText("主会话正在拆分并发锁模块改动")).toBeInTheDocument();
      expect(screen.getByLabelText("任务检查器")).toBeInTheDocument();
      expect(screen.queryByLabelText("子 Agent 侧边栏")).not.toBeInTheDocument();

      const trackBar = screen.getByRole("navigation", { name: "会话轨道切换" });
      const primaryTab = within(trackBar).getByRole("tab", { name: "主开发会话" });
      const subTab = within(trackBar).getByRole("tab", { name: "补齐支付单测" });
      const trackToggleBtn = within(trackBar).getByRole("button", { name: "展开子 Agent 侧边栏" });
      expect(primaryTab).toHaveAttribute("aria-selected", "true");
      expect(subTab).toHaveAttribute("aria-selected", "false");
      expect(trackToggleBtn).toHaveAttribute("aria-pressed", "false");

      // 确认初始实时流订阅指向主会话 sess-main-01
      await waitFor(() => {
        expect(invokeMock).toHaveBeenCalledWith(
          "hub_subscribe_agent_session",
          expect.objectContaining({
            taskId: "task-ws-01",
            sessionId: "sess-main-01",
            generation: "gen-main",
          }),
        );
      });

      // 点击子 Agent 胶囊 -> 独立子 Agent 侧边栏展开并自动隐藏功能栏（不叠放），主会话保持不动，实时流切到 sess-sub-01
      await user.click(subTab);

      expect(subTab).toHaveAttribute("aria-selected", "true");
      expect(primaryTab).toHaveAttribute("aria-selected", "false");
      const collapseToggleBtn = within(trackBar).getByRole("button", { name: "收起子 Agent 侧边栏" });
      expect(collapseToggleBtn).toHaveAttribute("aria-pressed", "true");

      expect(within(mainStage).getByText("主会话正在拆分并发锁模块改动")).toBeInTheDocument();
      const sidePane = screen.getByLabelText("子 Agent 侧边栏");
      expect(sidePane).not.toHaveClass("is-overlay");
      expect(await within(sidePane).findByText("子 Agent 已补齐 5 条支付边界单测")).toBeInTheDocument();
      expect(screen.queryByLabelText("任务检查器")).not.toBeInTheDocument();
      expect(within(sidePane).queryByRole("button", { name: "切回任务检查器" })).not.toBeInTheDocument();

      await waitFor(() => {
        expect(invokeMock).toHaveBeenCalledWith(
          "hub_unsubscribe_agent_session",
          expect.objectContaining({ subscriptionId: expect.any(String) }),
        );
        expect(invokeMock).toHaveBeenCalledWith(
          "hub_subscribe_agent_session",
          expect.objectContaining({
            taskId: "task-ws-01",
            sessionId: "sess-sub-01",
            generation: "gen-main",
          }),
        );
      });

      // 点击轨道栏主会话胶囊 -> 聚焦主会话，不关闭子 Agent 侧边栏
      await user.click(primaryTab);
      expect(primaryTab).toHaveAttribute("aria-selected", "true");
      expect(screen.getByLabelText("子 Agent 侧边栏")).toBeInTheDocument();

      // 点击轨道条独立「收起子 Agent 侧边栏」按钮 -> 收起侧边栏（不强行弹回功能栏），实时流立即交还主会话
      await user.click(collapseToggleBtn);
      expect(screen.queryByLabelText("子 Agent 侧边栏")).not.toBeInTheDocument();
      expect(screen.queryByLabelText("任务检查器")).not.toBeInTheDocument();
      expect(within(mainStage).getByText("主会话正在拆分并发锁模块改动")).toBeInTheDocument();

      // 确认流订阅轨迹依次经过主会话 -> 子 Agent -> 主会话
      await waitFor(() => {
        const subscribed = invokeMock.mock.calls
          .filter(([cmd]) => cmd === "hub_subscribe_agent_session")
          .map(([, args]) => (args as { sessionId?: string }).sessionId);
        const transitions = subscribed.filter((id, idx) => idx === 0 || id !== subscribed[idx - 1]);
        expect(transitions).toEqual(["sess-main-01", "sess-sub-01", "sess-main-01"]);
      });
    });

    it("右侧功能栏与子 Agent 侧边栏独立开关且互斥显示：打开其一自动隐藏另一侧，互不叠放，并保留多标签与独立恢复入口", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const task = createSampleTask({ task_id: "task-multi-sub", delivery_id: null });
      const agent = createSampleAgentSummary({ task_id: "task-multi-sub" });
      const query = createWorkspaceQueryMock(task, agent);
      const command = vi.fn<Hub["command"]>(async () => ({
        ok: true,
        receipt: { command_id: "cmd-sub-msg", idempotency_key: "idem-sub", status: 202, result: { state: "queued" } },
      }));
      const hub = createMockHub({ query, command });

      function WorkspaceWithInspectorToggle() {
        const [inspectorCollapsed, setInspectorCollapsed] = useState(false);
        return (
          <UxModeProvider>
            <button type="button" onClick={() => setInspectorCollapsed(v => !v)}>
              顶栏功能栏开关
            </button>
            <ConversationalWorkspace
              hub={hub}
              nav={nav}
              taskId="task-multi-sub"
              summaryItem={createSampleTaskSummary({ task_id: "task-multi-sub" })}
              creatingMode={false}
              createFocusSignal={0}
              inspectorCollapsed={inspectorCollapsed}
              inspectorIsOverlay={false}
              onTaskCreated={vi.fn()}
              onStartNewTask={vi.fn()}
              onOpenRawDeclaration={vi.fn()}
              onCloseInspectorOverlay={() => setInspectorCollapsed(true)}
              onHideInspector={() => setInspectorCollapsed(true)}
            />
          </UxModeProvider>
        );
      }

      render(<WorkspaceWithInspectorToggle />);

      // 1. 初始主会话在中间，右侧是功能栏（任务检查器）并展示「会话关系」卡片，子 Agent 侧边栏默认未展开
      const mainStage = screen.getByRole("main", { name: "对话工作区" });
      expect(await within(mainStage).findByText("主会话正在拆分并发锁模块改动")).toBeInTheDocument();
      const relCard = screen.getByRole("region", { name: "会话关系" });
      expect(within(relCard).getByText("会话关系 · 2 个运行中")).toBeInTheDocument();
      expect(screen.queryByLabelText("子 Agent 侧边栏")).not.toBeInTheDocument();

      // 2. 点击「会话关系」中的第 1 个运行中子 Agent -> 子 Agent 侧边栏展开并自动隐藏功能栏（不叠放），主会话保持不动
      await user.click(within(relCard).getByRole("button", { name: /补齐支付单测/ }));

      expect(within(mainStage).getByText("主会话正在拆分并发锁模块改动")).toBeInTheDocument();
      expect(screen.queryByLabelText("任务检查器")).not.toBeInTheDocument();
      const sidePane = screen.getByLabelText("子 Agent 侧边栏");
      expect(await within(sidePane).findByText("子 Agent 已补齐 5 条支付边界单测")).toBeInTheDocument();

      // 验证隶属来源条显示任务名、隔离写分支徽标与状态胶囊
      const originBar = within(sidePane).getByLabelText("子 Agent 隶属信息");
      expect(originBar).toHaveTextContent("隶属于 · 重构结算并发锁");
      expect(within(originBar).getByText("隔离写")).toBeInTheDocument();
      expect(within(originBar).getByText("· sub/pay-tests")).toBeInTheDocument();
      expect(within(originBar).getByText("运行中")).toBeInTheDocument();

      // 3. 点击标签栏右侧「+」弹出列表，按 Escape 关闭并把焦点归还给「+」按钮
      const addBtn = within(sidePane).getByRole("button", { name: "添加子 Agent 标签" });
      await user.click(addBtn);
      expect(within(sidePane).getByRole("menu", { name: "选择要打开的子 Agent" })).toBeInTheDocument();

      fireEvent.keyDown(window, { key: "Escape" });
      expect(within(sidePane).queryByRole("menu", { name: "选择要打开的子 Agent" })).not.toBeInTheDocument();
      expect(addBtn).toHaveFocus();

      // 4. 再次点击「+」追加第 2 个子 Agent，确认两个标签同时存在且主会话不动
      await user.click(addBtn);
      const pickerMenu = within(sidePane).getByRole("menu", { name: "选择要打开的子 Agent" });
      await user.click(within(pickerMenu).getByRole("menuitem", { name: /核查订单表索引/ }));

      const tabList = within(sidePane).getByRole("tablist", { name: "已打开的子 Agent 标签页" });
      const tab1 = within(tabList).getByRole("tab", { name: "补齐支付单测" });
      const tab2 = within(tabList).getByRole("tab", { name: "核查订单表索引" });
      expect(tab1).toHaveAttribute("aria-selected", "false");
      expect(tab2).toHaveAttribute("aria-selected", "true");
      expect(await within(sidePane).findByText("已完成订单表索引基数核查")).toBeInTheDocument();
      expect(within(originBar).getByText("只读")).toBeInTheDocument();
      expect(within(mainStage).getByText("主会话正在拆分并发锁模块改动")).toBeInTheDocument();
      expect(screen.queryByLabelText("任务检查器")).not.toBeInTheDocument();

      // 5. 点击第 1 个标签切换回第 1 个子 Agent，并通过主对话 SubagentCard「继续发消息」聚焦输入框发消息
      await user.click(tab1);
      expect(tab1).toHaveAttribute("aria-selected", "true");
      expect(await within(sidePane).findByText("子 Agent 已补齐 5 条支付边界单测")).toBeInTheDocument();

      const subagentCard = within(mainStage).getByLabelText("子 Agent 补齐支付单测");
      await user.click(within(subagentCard).getByRole("button", { name: "继续发消息" }));
      const subInput = within(sidePane).getByLabelText("输入发给子 Agent 的消息");
      expect(subInput).toHaveFocus();
      await user.type(subInput, "请顺带覆盖退款幂等场景");
      await user.click(within(sidePane).getByRole("button", { name: "加入队列" }));
      await waitFor(() => {
        expect(command).toHaveBeenCalledWith(
          "/api/tasks/task-multi-sub/agent-sessions/sess-sub-01/messages",
          expect.objectContaining({ content: "请顺带覆盖退款幂等场景", mode: "queue" }),
          "POST",
          expect.any(Object),
        );
      });

      // 6. 点击顶栏功能栏开关 -> 展开功能栏并自动隐藏子 Agent 侧边栏（保留已打开 2 个标签），功能栏出现「展开侧边栏（2）」
      const inspectorToggle = screen.getByRole("button", { name: "顶栏功能栏开关" });
      await user.click(inspectorToggle);
      expect(screen.queryByLabelText("子 Agent 侧边栏")).not.toBeInTheDocument();
      const reopenedRail = screen.getByLabelText("任务检查器");
      expect(reopenedRail).toBeInTheDocument();

      // 通过功能栏内「展开侧边栏（2）」重新展开 -> 自动隐藏功能栏并完整保留两个原标签与激活态
      await user.click(within(reopenedRail).getByRole("button", { name: "展开侧边栏（2）" }));
      const reopenedByRail = screen.getByLabelText("子 Agent 侧边栏");
      expect(reopenedByRail).toBeInTheDocument();
      expect(screen.queryByLabelText("任务检查器")).not.toBeInTheDocument();
      expect(within(reopenedByRail).getByRole("tab", { name: "补齐支付单测" })).toHaveAttribute("aria-selected", "true");
      expect(within(reopenedByRail).getByRole("tab", { name: "核查订单表索引" })).toBeInTheDocument();

      // 7. 点击侧边栏隐藏按钮 -> 仅隐藏子 Agent 侧边栏（不强行弹回功能栏），再通过轨道条独立按钮一键恢复原 2 个标签
      await user.click(within(reopenedByRail).getByRole("button", { name: "隐藏子 Agent 侧边栏" }));
      expect(screen.queryByLabelText("子 Agent 侧边栏")).not.toBeInTheDocument();
      expect(screen.queryByLabelText("任务检查器")).not.toBeInTheDocument();

      const trackBar = screen.getByRole("navigation", { name: "会话轨道切换" });
      await user.click(within(trackBar).getByRole("button", { name: "展开子 Agent 侧边栏" }));
      const reopenedByTrack = screen.getByLabelText("子 Agent 侧边栏");
      expect(reopenedByTrack).toBeInTheDocument();
      expect(screen.queryByLabelText("任务检查器")).not.toBeInTheDocument();
      expect(within(reopenedByTrack).getByRole("tab", { name: "补齐支付单测" })).toHaveAttribute("aria-selected", "true");
      expect(within(reopenedByTrack).getByRole("tab", { name: "核查订单表索引" })).toBeInTheDocument();

      // 8. 关闭单个标签自动切到剩余标签，关闭最后一个标签自动隐藏子 Agent 侧边栏
      await user.click(within(reopenedByTrack).getByRole("button", { name: "关闭标签：补齐支付单测" }));
      const remainingTab = within(reopenedByTrack).getByRole("tab", { name: "核查订单表索引" });
      expect(remainingTab).toHaveAttribute("aria-selected", "true");
      expect(within(reopenedByTrack).queryByRole("tab", { name: "补齐支付单测" })).not.toBeInTheDocument();

      await user.click(within(reopenedByTrack).getByRole("button", { name: "关闭标签：核查订单表索引" }));
      expect(screen.queryByLabelText("子 Agent 侧边栏")).not.toBeInTheDocument();
      expect(screen.queryByLabelText("任务检查器")).not.toBeInTheDocument();
    });

    it("窄屏下打开子 Agent 侧边栏自动收起功能栏浮层并以独立浮层展示，Escape 分层关闭菜单与侧边栏", async () => {
      setViewportWidth(1080);
      const user = userEvent.setup();
      const nav = createNav();
      const task = createSampleTask({ task_id: "task-narrow-sub", delivery_id: null });
      const agent = createSampleAgentSummary({ task_id: "task-narrow-sub" });
      const query = createWorkspaceQueryMock(task, agent);
      const hub = createMockHub({ query });
      const onHideInspector = vi.fn();

      function NarrowWorkspace() {
        const [inspectorCollapsed, setInspectorCollapsed] = useState(false);
        return (
          <UxModeProvider>
            <ConversationalWorkspace
              hub={hub}
              nav={nav}
              taskId="task-narrow-sub"
              summaryItem={createSampleTaskSummary({ task_id: "task-narrow-sub" })}
              creatingMode={false}
              createFocusSignal={0}
              inspectorCollapsed={inspectorCollapsed}
              inspectorIsOverlay
              onTaskCreated={vi.fn()}
              onStartNewTask={vi.fn()}
              onOpenRawDeclaration={vi.fn()}
              onCloseInspectorOverlay={() => setInspectorCollapsed(true)}
              onHideInspector={() => {
                onHideInspector();
                setInspectorCollapsed(true);
              }}
            />
          </UxModeProvider>
        );
      }

      render(<NarrowWorkspace />);

      // 初始功能栏浮层打开
      const mainStage = screen.getByRole("main", { name: "对话工作区" });
      expect(await within(mainStage).findByText("主会话正在拆分并发锁模块改动")).toBeInTheDocument();
      const rail = screen.getByLabelText("任务检查器");
      expect(rail).toHaveClass("is-overlay");

      // 在功能栏内点击子 Agent -> 自动收起功能栏浮层，子 Agent 侧边栏以独立浮层打开，不叠放两层抽屉
      const relCard = within(rail).getByRole("region", { name: "会话关系" });
      await user.click(within(relCard).getByRole("button", { name: /补齐支付单测/ }));

      const sidePane = screen.getByLabelText("子 Agent 侧边栏");
      expect(sidePane).toHaveClass("is-overlay");
      expect(screen.queryByLabelText("任务检查器")).not.toBeInTheDocument();
      expect(onHideInspector).toHaveBeenCalledTimes(1);

      // 在浮层内打开「+」菜单后按 Escape -> 仅关闭菜单并把焦点归还「+」按钮，不关浮层
      const addBtn = within(sidePane).getByRole("button", { name: "添加子 Agent 标签" });
      await user.click(addBtn);
      expect(within(sidePane).getByRole("menu", { name: "选择要打开的子 Agent" })).toBeInTheDocument();
      fireEvent.keyDown(window, { key: "Escape" });
      expect(within(sidePane).queryByRole("menu", { name: "选择要打开的子 Agent" })).not.toBeInTheDocument();
      expect(addBtn).toHaveFocus();
      expect(screen.getByLabelText("子 Agent 侧边栏")).toBeInTheDocument();

      // 再次按 Escape -> 关闭子 Agent 侧边栏浮层
      fireEvent.keyDown(window, { key: "Escape" });
      expect(screen.queryByLabelText("子 Agent 侧边栏")).not.toBeInTheDocument();
    });

    it("1200px 视口打开子 Agent 侧边栏自动隐藏功能栏后可直接停靠并排展示（无双右栏挤占）", async () => {
      setViewportWidth(1200);
      const user = userEvent.setup();
      const nav = createNav();
      const task = createSampleTask({ task_id: "task-mid-sub", delivery_id: null });
      const agent = createSampleAgentSummary({ task_id: "task-mid-sub" });
      const query = createWorkspaceQueryMock(task, agent);
      const hub = createMockHub({ query });

      function MidHost() {
        const [inspectorCollapsed, setInspectorCollapsed] = useState(false);
        return (
          <UxModeProvider>
            <ConversationalWorkspace
              hub={hub}
              nav={nav}
              taskId="task-mid-sub"
              summaryItem={createSampleTaskSummary({ task_id: "task-mid-sub" })}
              creatingMode={false}
              createFocusSignal={0}
              inspectorCollapsed={inspectorCollapsed}
              inspectorIsOverlay={false}
              onTaskCreated={vi.fn()}
              onStartNewTask={vi.fn()}
              onOpenRawDeclaration={vi.fn()}
              onCloseInspectorOverlay={() => setInspectorCollapsed(true)}
              onHideInspector={() => setInspectorCollapsed(true)}
            />
          </UxModeProvider>
        );
      }

      render(<MidHost />);

      const mainStage = screen.getByRole("main", { name: "对话工作区" });
      expect(await within(mainStage).findByText("主会话正在拆分并发锁模块改动")).toBeInTheDocument();

      const relCard = screen.getByRole("region", { name: "会话关系" });
      await user.click(within(relCard).getByRole("button", { name: /补齐支付单测/ }));

      const sidePane = screen.getByLabelText("子 Agent 侧边栏");
      expect(sidePane).not.toHaveClass("is-overlay");
      expect(screen.queryByLabelText("任务检查器")).not.toBeInTheDocument();
    });

    it("SessionTrackBar 仅有主会话时隐藏，多轨道支持 Ctrl+Alt+ArrowRight / ArrowLeft 快捷切换", () => {
      const onSelectSession = vi.fn();
      const primary = createSampleSessionSummary({
        session_id: "sess-main-01",
        session_kind: "primary",
        parent_session_id: null,
        title: "主开发会话",
      });
      const sub = createSampleSessionSummary({
        session_id: "sess-sub-01",
        session_kind: "subagent_readonly",
        parent_session_id: "sess-main-01",
        title: "排查日志索引",
      });

      const { rerender } = render(
        <SessionTrackBar
          sessions={[primary]}
          activeSessionId="sess-main-01"
          onSelectSession={onSelectSession}
        />,
      );
      expect(screen.queryByRole("navigation", { name: "会话轨道切换" })).not.toBeInTheDocument();

      rerender(
        <SessionTrackBar
          sessions={[primary, sub]}
          activeSessionId="sess-main-01"
          onSelectSession={onSelectSession}
        />,
      );
      expect(screen.getByRole("navigation", { name: "会话轨道切换" })).toBeInTheDocument();

      fireEvent.keyDown(window, { key: "ArrowRight", ctrlKey: true, altKey: true });
      expect(onSelectSession).toHaveBeenLastCalledWith("sess-sub-01");
    });

    it("存在 human_owned 人工接管工作区时底部 AgentComposer 进入只读提示状态，禁止向 Agent 发送消息", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const onStartNewTask = vi.fn();
      const task = createSampleTask({ task_id: "task-handoff-01", delivery_id: null });
      const baseAgent = createSampleAgentSummary({ task_id: "task-handoff-01" });
      const handoffAgent: TaskAgentSummary = {
        ...baseAgent,
        work_items: [
          {
            ...baseAgent.work_items[0],
            workspace_id: "ws-human-01",
            handoff_id: "hoff-01",
            handoff_state: "human_owned",
          },
        ],
        sessions: [baseAgent.sessions[0]],
      };
      const hub = createMockHub({
        query: createWorkspaceQueryMock(task, handoffAgent),
      });

      render(
        <UxModeProvider>
          <ConversationalWorkspace
            hub={hub}
            nav={nav}
            taskId="task-handoff-01"
            summaryItem={createSampleTaskSummary({ task_id: "task-handoff-01" })}
            creatingMode={false}
            createFocusSignal={0}
            inspectorCollapsed={false}
            inspectorIsOverlay={false}
            onTaskCreated={vi.fn()}
            onStartNewTask={onStartNewTask}
            onOpenRawDeclaration={vi.fn()}
            onCloseInspectorOverlay={vi.fn()}
          />
        </UxModeProvider>,
      );

      expect(await screen.findByText("主会话正在拆分并发锁模块改动")).toBeInTheDocument();
      expect(screen.getByText("工作区已由人工接管")).toBeInTheDocument();

      // 底部输入框与发送按钮不可用，改为只读提示条
      expect(screen.queryByLabelText("输入发给 Agent 的消息")).not.toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "发送" })).not.toBeInTheDocument();
      expect(
        screen.getByText("当前工作区处于人工接管状态，请先完成编辑并交还工作区后再向 Agent 发送消息。"),
      ).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: "新建后续任务" }));
      expect(onStartNewTask).toHaveBeenCalledTimes(1);
    });

    it("TaskContextRail 与 ConversationalWorkspace 优先展示 task.title 而非旧 declaration.title，并在已置顶时展示图钉标记", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const baseDecl = createSampleTask().declaration;
      const customTask = createSampleTask({
        task_id: "task-custom-title",
        delivery_id: null,
        title: "自定义展示标题：支付幂等改造",
        pinned: true,
        pinned_at: "2026-12-29T01:59:00Z",
        declaration: {
          ...baseDecl,
          title: "旧声明原始标题",
        },
      });
      const agent = createSampleAgentSummary({ task_id: "task-custom-title" });
      const hub = createMockHub({
        query: createWorkspaceQueryMock(customTask, agent),
      });

      const first = render(
        <UxModeProvider>
          <ConversationalWorkspace
            hub={hub}
            nav={nav}
            taskId="task-custom-title"
            summaryItem={createSampleTaskSummary({
              task_id: "task-custom-title",
              title: "自定义展示标题：支付幂等改造",
              pinned: true,
              pinned_at: "2026-12-29T01:59:00Z",
            })}
            creatingMode={false}
            createFocusSignal={0}
            inspectorCollapsed={false}
            inspectorIsOverlay={false}
            onTaskCreated={vi.fn()}
            onStartNewTask={vi.fn()}
            onOpenRawDeclaration={vi.fn()}
            onCloseInspectorOverlay={vi.fn()}
          />
        </UxModeProvider>,
      );

      // 1. TaskContextRail 优先显示 task.title 与已置顶标记
      const statusCard = await screen.findByRole("region", { name: "任务状态与控制" });
      expect(within(statusCard).getByRole("heading", { name: "自定义展示标题：支付幂等改造" })).toBeInTheDocument();
      expect(within(statusCard).queryByText("旧声明原始标题")).not.toBeInTheDocument();
      expect(within(statusCard).getByLabelText("已置顶")).toBeInTheDocument();

      // 2. 查看全部 Diff 抽屉使用 task.title
      const diffCard = screen.getByRole("region", { name: "代码改动与工作区" });
      await user.click(within(diffCard).getByRole("button", { name: "查看全部 Diff" }));
      expect(nav.openDrawer).toHaveBeenCalledWith(expect.objectContaining({
        kind: "diff",
        taskId: "task-custom-title",
        title: "自定义展示标题：支付幂等改造 · 代码改动",
      }));

      // 3. 删除确认弹窗使用 task.title
      await user.click(within(statusCard).getByRole("button", { name: "删除" }));
      const deleteDialog = screen.getByRole("dialog", { name: "确认删除此任务？" });
      expect(within(deleteDialog).getByText("自定义展示标题：支付幂等改造")).toBeInTheDocument();
      expect(within(deleteDialog).queryByText("旧声明原始标题")).not.toBeInTheDocument();
      await user.click(within(deleteDialog).getByRole("button", { name: "取消" }));

      // 4. 子 Agent 侧边栏隶属来源条使用 task.title
      const relCard = screen.getByRole("region", { name: "会话关系" });
      await user.click(within(relCard).getByRole("button", { name: /补齐支付单测/ }));
      const sidePane = screen.getByLabelText("子 Agent 侧边栏");
      const originBar = within(sidePane).getByLabelText("子 Agent 隶属信息");
      expect(originBar).toHaveTextContent("隶属于 · 自定义展示标题：支付幂等改造");
      expect(originBar).not.toHaveTextContent("旧声明原始标题");

      first.unmount();

      // 5. 草稿阶段卡片也优先显示 task.title
      const draftTask = createSampleTask({
        task_id: "task-draft-title",
        delivery_id: null,
        state: "draft",
        title: "草稿自定义标题",
        declaration: {
          ...baseDecl,
          title: "草稿旧声明标题",
        },
      });
      const draftHub = createMockHub({
        query: vi.fn(async (route: string) => {
          if (route === "/api/tasks/task-draft-title") return draftTask;
          if (route === "/api/projects/proj-demo/model-configs") return createSampleModelCatalog();
          throw new Error(`未预期的草稿查询：${route}`);
        }) as unknown as Hub["query"],
      });

      render(
        <UxModeProvider>
          <ConversationalWorkspace
            hub={draftHub}
            nav={nav}
            taskId="task-draft-title"
            creatingMode={false}
            createFocusSignal={0}
            inspectorCollapsed={false}
            inspectorIsOverlay={false}
            onTaskCreated={vi.fn()}
            onStartNewTask={vi.fn()}
            onOpenRawDeclaration={vi.fn()}
            onCloseInspectorOverlay={vi.fn()}
          />
        </UxModeProvider>,
      );

      const draftMain = screen.getByRole("main", { name: "对话工作区" });
      expect(await within(draftMain).findByRole("heading", { name: "草稿自定义标题" })).toBeInTheDocument();
      expect(within(screen.getByLabelText("任务检查器")).getByRole("heading", { name: "草稿自定义标题" })).toBeInTheDocument();
      expect(screen.queryByText("草稿旧声明标题")).not.toBeInTheDocument();
    });

    it("顶栏 ShellHeader 支持三态主题切换（system / light / dark）与左栏、右栏检查器折叠回调", async () => {
      const user = userEvent.setup();
      const hub = createMockHub();
      const onCycleThemeSpy = vi.fn();
      const onToggleSidebarSpy = vi.fn();
      const onToggleInspectorSpy = vi.fn();

      const THEME_ORDER: ThemePreference[] = ["system", "light", "dark"];

      function InteractiveHeader({ inspectorAvailable = true }: { inspectorAvailable?: boolean }) {
        const [theme, setTheme] = useState<ThemePreference>("system");
        const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
        const [inspectorCollapsed, setInspectorCollapsed] = useState(true);

        return (
          <UxModeProvider>
            <ShellHeader
              hub={hub}
              themePreference={theme}
              sidebarCollapsed={sidebarCollapsed}
              inspectorCollapsed={inspectorCollapsed}
              inspectorAvailable={inspectorAvailable}
              onToggleSidebar={() => {
                onToggleSidebarSpy();
                setSidebarCollapsed(v => !v);
              }}
              onToggleInspector={() => {
                onToggleInspectorSpy();
                setInspectorCollapsed(v => !v);
              }}
              onCycleTheme={() => {
                onCycleThemeSpy();
                setTheme(prev => THEME_ORDER[(THEME_ORDER.indexOf(prev) + 1) % THEME_ORDER.length]);
              }}
              onOpenPalette={vi.fn()}
              onOpenConnection={vi.fn()}
              onCreateProject={vi.fn()}
            />
          </UxModeProvider>
        );
      }

      const { rerender } = render(<InteractiveHeader inspectorAvailable />);

      // 三态主题循环切换：system -> light -> dark -> system
      const systemThemeBtn = screen.getByRole("button", {
        name: "当前主题：跟随系统（点击切换为浅色）",
      });
      await user.click(systemThemeBtn);
      expect(onCycleThemeSpy).toHaveBeenCalledTimes(1);

      const lightThemeBtn = screen.getByRole("button", {
        name: "当前主题：浅色（点击切换为深色）",
      });
      await user.click(lightThemeBtn);
      expect(onCycleThemeSpy).toHaveBeenCalledTimes(2);

      const darkThemeBtn = screen.getByRole("button", {
        name: "当前主题：深色（点击切换为跟随系统）",
      });
      await user.click(darkThemeBtn);
      expect(onCycleThemeSpy).toHaveBeenCalledTimes(3);
      expect(
        screen.getByRole("button", { name: "当前主题：跟随系统（点击切换为浅色）" }),
      ).toBeInTheDocument();

      // 左栏折叠按钮回调与 aria-pressed 状态切换
      const sidebarBtn = screen.getByRole("button", { name: "折叠左侧任务栏" });
      expect(sidebarBtn).toHaveAttribute("aria-pressed", "true");
      await user.click(sidebarBtn);
      expect(onToggleSidebarSpy).toHaveBeenCalledTimes(1);
      expect(screen.getByRole("button", { name: "展开左侧任务栏" })).toHaveAttribute("aria-pressed", "false");

      // 右栏检查器折叠按钮回调与 aria-pressed / active 状态切换
      const inspectorBtn = screen.getByRole("button", { name: "展开任务检查器" });
      expect(inspectorBtn).toHaveAttribute("aria-pressed", "false");
      await user.click(inspectorBtn);
      expect(onToggleInspectorSpy).toHaveBeenCalledTimes(1);
      const expandedInspectorBtn = screen.getByRole("button", { name: "折叠任务检查器" });
      expect(expandedInspectorBtn).toHaveAttribute("aria-pressed", "true");
      expect(expandedInspectorBtn).toHaveClass("active");

      // 非任务对话页隐藏右栏检查器按钮
      rerender(<InteractiveHeader inspectorAvailable={false} />);
      expect(screen.queryByRole("button", { name: /任务检查器/ })).not.toBeInTheDocument();
    });

    it("awaiting_reply 阶段在左侧任务栏与右侧检查器均以平静中性色显示「等待回复」，不亮蓝色进行中圆点", () => {
      const hub = createMockHub();
      const nav = createNav();
      const fixedNow = Date.parse("2026-12-29T02:00:00Z");
      const awaitingSummary: TaskSummaryItem = createSampleTaskSummary({
        task_id: "task-await-01",
        title: "澄清部署端口需求",
        state: "active",
        stage: "awaiting_reply",
        attention: null,
        changed_files_count: 0,
        lines_added: 0,
        lines_removed: 0,
        subagent_count: 0,
        active_subagent_count: 0,
      });
      const awaitingTask = createSampleTask({
        task_id: "task-await-01",
        title: "澄清部署端口需求",
        state: "active",
        stage: "awaiting_reply",
        attention: null,
      });

      const { container } = render(
        <HubClock value={() => fixedNow}>
          <UxModeProvider>
            <TaskThreadSidebar
              hub={hub}
              page="tasks"
              collapsed={false}
              isOverlay={false}
              connected
              hasProject
              creatingMode={false}
              selectedTaskId="task-await-01"
              search=""
              isSearching={false}
              activeTasks={[awaitingSummary]}
              activeLoading={false}
              activeLoadingMore={false}
              activeHasMore={false}
              activeError=""
              closedTasks={[]}
              closedTotalCount={0}
              closedExpanded={false}
              closedLoading={false}
              closedLoadingMore={false}
              closedHasMore={false}
              closedError=""
              inboxCount={0}
              deployBadgeCount={0}
              incidentCount={0}
              userName="林清"
              onSearchChange={vi.fn()}
              onSelectTask={vi.fn()}
              onNewTask={vi.fn()}
              onToggleClosedExpanded={vi.fn()}
              onLoadMoreActive={vi.fn()}
              onLoadMoreClosed={vi.fn()}
              onRefreshTasks={vi.fn()}
              onSelectPage={vi.fn()}
              onOpenConnection={vi.fn()}
              onExpandAndSearch={vi.fn()}
              onCloseOverlay={vi.fn()}
            />
            <TaskContextRail
              hub={hub}
              task={awaitingTask}
              summaryItem={awaitingSummary}
              agent={createSampleAgentSummary({ task_id: "task-await-01" })}
              activeSession={createSampleSessionSummary({ state: "waiting_input" })}
              mergeView={null}
              reports={[]}
              reworkIssues={[]}
              humanTests={[]}
              delivery={null}
              collapsed={false}
              isOverlay={false}
              starting={false}
              toggling={false}
              canOpenDiff={false}
              nav={nav}
              onCloseOverlay={vi.fn()}
              onStartTask={vi.fn()}
              onPauseOrResume={vi.fn()}
              onOpenCancel={vi.fn()}
              onOpenDelete={vi.fn()}
              onOpenDiff={vi.fn()}
              onOpenTakeover={vi.fn()}
              onOpenVerification={vi.fn()}
              onOpenHumanTest={vi.fn()}
              onOpenCompletionReport={vi.fn()}
              onOpenRework={vi.fn()}
              onRefreshAgent={vi.fn()}
            />
          </UxModeProvider>
        </HubClock>,
      );

      // 侧边栏：中性圆点（无 info / pulse）与 muted 文本「等待回复」
      const taskRow = container.querySelector(".ch-ws-task-row") as HTMLElement;
      const dot = taskRow.querySelector(".ch-ws-dot") as HTMLElement;
      expect(dot).toHaveClass("neutral");
      expect(dot).not.toHaveClass("info");
      expect(dot).not.toHaveClass("pulse");
      const statusLabel = taskRow.querySelector(".ch-ws-task-status-label") as HTMLElement;
      expect(statusLabel).toHaveTextContent("等待回复");
      expect(statusLabel).toHaveClass("muted");

      // 检查器：顶部状态徽标为 neutral「等待回复」，且四阶段条「开发」步不为 active 蓝高亮
      const statusCard = screen.getByRole("region", { name: "任务状态与控制" });
      const badge = statusCard.querySelector(".ch-status") as HTMLElement;
      expect(badge).toHaveClass("neutral");
      expect(badge).toHaveTextContent("等待回复");
      const deliveryCard = screen.getByRole("region", { name: "交付、验收与人测进度" });
      const devStep = within(deliveryCard).getAllByRole("listitem")[0];
      expect(devStep).toHaveTextContent("开发");
      expect(devStep).toHaveClass("pending");
      expect(devStep).not.toHaveClass("active");
    });
  });
});
