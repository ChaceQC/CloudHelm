import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NewTaskEmptyStage } from "../components/agent-conversation";
import { CompletionReportView } from "../components/CompletionReportView";
import { DeliveryProgress, type DeliveryProgressView } from "../components/DeliveryProgress";
import { resetFlowRuntimeBridge } from "../components/flow-launcher";
import { PipelineStrip } from "../components/PipelineStrip";
import { ReleasePreparation } from "../components/ReleasePreparation";
import { TaskContextRail } from "../components/workspace/TaskContextRail";
import { TaskInlineCards } from "../components/workspace/TaskInlineCards";
import { CreateTaskModal } from "../CreateTaskModal";
import { DeployHubPanel } from "../DeployHubPanel";
import type { AppNavigation } from "../lib/navigation";
import { clearQueryCache } from "../lib/queryCache";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import { UxModeProvider } from "../lib/uxMode";
import type {
  BuildListView,
  EngineeringRef,
  InboxPipelineItem,
  ModelConfigCatalogView,
  Project,
  ProjectEnvironmentRef,
  ProjectOverview,
  ReleasePage,
  RepositoryListView,
  RepositoryView,
  SourceAcceptanceRecord,
  SourceRevisionListView,
  SourceRevisionView,
  SourceVerificationListView,
  SourceVerificationView,
  Task,
  TaskCompletionReport,
  TaskMergeQueueView,
  TaskSummaryItem,
  TaskWorkflowPolicy,
  WorkspaceEditorView,
} from "../types";
import type { Hub } from "../useHub";

vi.mock("@tauri-apps/api/core", () => ({
  invoke: vi.fn(async () => ({})),
  isTauri: () => false,
}));

const FULL_WORKFLOW: TaskWorkflowPolicy = {
  mode: "full",
  after_code: "merge",
  run_build: true,
  run_acceptance: true,
  release_mode: "inherit",
  deployment_binding_ids: null,
};

const ALL_ACTIONS: ProjectOverview["available_actions"] = [
  "resource.read",
  "operation.query",
  "task.command",
  "task.cancel",
  "project.manage",
  "workspace.write",
  "fact.archive",
  "review.submit",
  "deployment.approve",
];

function makeRef(kind: EngineeringRef["kind"], objectId: string, revision = "1"): EngineeringRef {
  return {
    kind,
    object_id: objectId,
    revision,
    authority: "projects",
    digest: "sha256:" + "a".repeat(64),
    digest_algorithm: "sha256",
  };
}

function makeProject(overrides: Partial<Project> = {}): Project {
  return {
    schema_revision: "identity-r1",
    project_id: "proj-demo",
    name: "订单中心",
    owner_user_id: "user-admin",
    revision: 7,
    permission_revision: 1,
    policy_revision: 1,
    automation: {
      default_budget_amount: "15.00",
      default_budget_currency: "USD",
      max_auto_continue_rounds: 6,
      max_auto_rework_attempts: 3,
      default_human_test: "disabled",
      default_human_test_skip_allowed: false,
      default_deployment_binding_ids: ["bind-staging"],
      incident_investigation_budget_amount: "5.00",
      web_access_enabled: false,
      web_allowed_domains: [],
      delivery_policy: {
        target_branch: "refs/heads/main",
        default_resources: null,
        acceptance: "project",
        release: "after_acceptance",
        auto_deploy: false,
        monitoring: "disabled",
        incident_actions: [],
        auto_close_resolved_incidents: false,
      },
    },
    ...overrides,
  };
}

function makeEnvironments(): ProjectEnvironmentRef[] {
  return [
    {
      binding_id: "bind-staging",
      environment_id: "staging",
      target_id: "node-1",
      revision: 2,
      digest: "sha256:" + "1".repeat(64),
      live_release_id: "rel-01",
      active_operation_id: null,
      active_delivery_id: null,
      confirmed_delivery_id: null,
      version_status: "confirmed",
      observation_status: "current",
    },
    {
      binding_id: "bind-prod",
      environment_id: "prod",
      target_id: "node-2",
      revision: 3,
      digest: "sha256:" + "2".repeat(64),
      live_release_id: "rel-01",
      active_operation_id: null,
      active_delivery_id: null,
      confirmed_delivery_id: null,
      version_status: "confirmed",
      observation_status: "current",
    },
  ];
}

function makeRepo(): RepositoryView {
  return {
    repository_id: "repo-orders",
    project_id: "proj-demo",
    source_revision: 1,
    kind: "managed_bare",
    repository_url: "https://git.example.com/acme/order-service.git",
    credential_id: null,
    subdirectory: "",
    target_branch: "refs/heads/main",
    latest_commit: "a".repeat(40),
    latest_source_revision_id: "srev-main-01",
    source: {
      schema_revision: "workspace-git-r1",
      project_id: "proj-demo",
      source_id: "repo-orders",
      source_revision: 1,
      kind: "managed_bare",
      target_branch: "refs/heads/main",
      source_prefix: "",
      object_format: "sha1",
      access_mode: "read_write",
    },
    latest_commit_summary: {
      sha: "a".repeat(40),
      subject: "修复订单超时关闭",
      authored_at: "2026-12-28T08:00:00Z",
    },
    registered_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-28T08:00:00Z",
  };
}

function makeRevisions(): SourceRevisionView[] {
  return [
    {
      source_revision_id: "srev-main-01",
      project_id: "proj-demo",
      repository_id: "repo-orders",
      branch: "refs/heads/main",
      commit_sha: "a".repeat(40),
      subdirectory: "",
      tree_id: "b".repeat(40),
      file_manifest_digest: "sha256:" + "c".repeat(64),
      git_ref: "refs/heads/main",
      origin_kind: "merge",
      origin_operation_id: null,
      digest: "sha256:" + "d".repeat(64),
      created_at: "2026-12-28T08:00:00Z",
      source_ref: {
        kind: "source",
        object_id: "repo-orders",
        revision: "a".repeat(40),
        authority: "projects",
        digest: "sha256:" + "c".repeat(64),
        digest_algorithm: "sha256",
      },
      commit_summary: {
        sha: "a".repeat(40),
        subject: "修复订单超时关闭",
        authored_at: "2026-12-28T08:00:00Z",
      },
    },
    {
      source_revision_id: "srev-main-00",
      project_id: "proj-demo",
      repository_id: "repo-orders",
      branch: "refs/heads/main",
      commit_sha: "9".repeat(40),
      subdirectory: "",
      tree_id: "8".repeat(40),
      file_manifest_digest: "sha256:" + "7".repeat(64),
      git_ref: "refs/heads/main",
      origin_kind: "git_fetch",
      origin_operation_id: null,
      digest: "sha256:" + "6".repeat(64),
      created_at: "2026-12-27T08:00:00Z",
      source_ref: {
        kind: "source",
        object_id: "repo-orders",
        revision: "9".repeat(40),
        authority: "projects",
        digest: "sha256:" + "7".repeat(64),
        digest_algorithm: "sha256",
      },
      commit_summary: {
        sha: "9".repeat(40),
        subject: "初始化订单服务",
        authored_at: "2026-12-27T08:00:00Z",
      },
    },
  ];
}

function makeModelCatalog(): ModelConfigCatalogView {
  return {
    schema_revision: "model-config-r2",
    project_id: "proj-demo",
    can_manage_global: true,
    can_manage_project: true,
    secret_store_ready: true,
    global_configs: [],
    project_configs: [
      {
        config_id: "cfg-gpt",
        scope_kind: "project",
        project_id: "proj-demo",
        display_name: "主力审查模型",
        api_protocol: "openai_responses",
        base_url: "https://api.example.com/v1",
        auth_mode: "secret_store",
        has_secret: true,
        secret_version_id: "sv-1",
        key_hint: "sk-...1234",
        default_model_name: "gpt-5.4",
        price_revision: "price-r1",
        is_scope_default: true,
        is_effective_default: true,
        models: [
          {
            model_id: "gpt-5.4",
            display_name: "GPT-5.4",
            context_window_tokens: 200000,
            max_output_tokens: 16384,
            response_model_match: "prefix",
            default_reasoning_effort: "medium",
            default_service_tier: null,
            pricing: {
              basis: "custom",
              currency: "USD",
              token_unit: 1000000,
              short: { input_rate: "2.5", cached_input_rate: "0.25", cache_write_rate: null, output_rate: "10.0" },
              long_context_threshold_tokens: null,
              long: null,
              missing_cache_policy: "flat_input_rate",
              service_tier_multipliers: {},
            },
          },
        ],
        request_options: {
          send_openai_store: null,
          reasoning_effort: "medium",
          service_tier: null,
          temperature: null,
          extra_headers: {},
        },
        enabled: true,
        revision: 1,
        created_at: "2026-12-20T00:00:00Z",
      },
    ],
    effective_default: {
      config_id: "cfg-gpt",
      revision: 1,
      scope_kind: "project",
      project_id: "proj-demo",
      model_name: "gpt-5.4",
      reason: "project_explicit_default",
    },
    official_presets: [],
  };
}

function makeReleasesPage(): ReleasePage {
  return {
    items: [
      {
        object_id: "rel-v2",
        release_id: "rel-v2",
        sequence_number: 2,
        source_kind: "source_revision",
        source_revision_id: "srev-main-01",
        commit_sha: "a".repeat(40),
        target_branch: "refs/heads/main",
        task_id: null,
        task_title: "订单超时关闭修复版",
        change_summary: "修复超时关单并发问题",
        delivery_id: "deliv-prev-01",
        latest_delivery_id: "deliv-prev-01",
        build_operation_id: "build-op-01",
        validation_operation_id: "rv-op-01",
        service_names: ["api"],
        valid: true,
        invalid_reasons: [],
        revoked_at: null,
        revoked_reason: null,
        created_at: "2026-12-28T09:00:00Z",
        digest: "sha256:" + "e".repeat(64),
      },
    ],
    next_cursor: null,
    total_count: 1,
  };
}

function makeSourceVerifications(): SourceVerificationView[] {
  return [
    {
      verification_id: "srcver-pass-01",
      project_id: "proj-demo",
      source_id: "repo-orders",
      source_revision_id: "srev-main-01",
      mode: "ai_review",
      status: "succeeded",
      commands: [],
      prompt: "检查权限边界",
      build_operation_id: null,
      acceptance_id: "acc-pass-01",
      delivery_id: null,
      summary: { files_reviewed: 12, model_name: "gpt-5.4" },
      output_markdown: "## 审查结论\n\n未发现高危权限绕过问题。",
      error_code: null,
      command_id: "cmd-sv-01",
      created_at: "2026-12-28T10:00:00Z",
      updated_at: "2026-12-28T10:01:00Z",
      finished_at: "2026-12-28T10:01:00Z",
    },
  ];
}

function makeNav(): AppNavigation {
  return {
    goPage: vi.fn(),
    openFiles: vi.fn(),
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

function makeHub(overrides: Partial<Hub> = {}): Hub {
  const project = overrides.project ?? makeProject();
  const environments = overrides.environments ?? makeEnvironments();
  const availableActions = (overrides.availableActions ?? ALL_ACTIONS) as ProjectOverview["available_actions"];
  const overview: ProjectOverview = {
    schema_revision: "overview-r1",
    stream_id: "stream-demo",
    permission_revision: 1,
    project,
    captured_at: "2026-12-28T10:00:00Z",
    cursor: 10,
    available_actions: [...availableActions],
    counts: {
      tasks_total: 1,
      tasks_active: 1,
      plans_total: 0,
      releases_total: 1,
      environments_total: environments.length,
      plans_pending_approval: 0,
      config_todos_open: 0,
      incidents_open: 0,
      human_tests_pending: 0,
    },
    environments,
  };

  return {
    connection: "live",
    connectedLive: true,
    writable: true,
    generation: "gen-flow-test",
    scopeEpoch: 1,
    identity: {
      schema_revision: "identity-r1",
      user_id: "user-admin",
      username: "linqing",
      display_name: "林清",
      session_id: "sess-1",
      expires_at: "2027-01-01T00:00:00Z",
      access_expires_at: "2026-12-28T10:30:00Z",
    },
    savedAccounts: [],
    currentHubUrl: "https://hub.example.com",
    currentAccountId: "acct-admin",
    autoLoggingInAccount: null,
    project,
    overview,
    inbox: null,
    projects: [project],
    selectedProjectId: project.project_id,
    environments,
    counts: overview.counts,
    availableActions,
    projectAccessDenied: false,
    projectAccessError: "",
    domainRevs: { ...INITIAL_DOMAIN_REVS },
    pending: [],
    events: [],
    receipt: null,
    receiptHistory: [],
    lastFeedback: null,
    stackHealth: {
      api: { online: true },
      worker: { online: true, last_heartbeat_at: "2026-12-28T10:00:00Z" },
      database: { online: true },
      runners: [],
      remote_targets: [],
    } as unknown as Hub["stackHealth"],
    now: () => Date.parse("2026-12-28T10:05:00Z"),
    deletedIdsOf: () => new Set<string>(),
    isBusy: () => false,
    can: (action: string) => (availableActions as readonly string[]).includes(action),
    whyCannot: (action?: string) => (action && !(availableActions as readonly string[]).includes(action) ? `缺少「${action}」权限` : undefined),
    query: vi.fn(async () => ({}) as never),
    postRead: vi.fn(async (route: string) => {
      if (route.endsWith("/deployment-requirements")) {
        return { issues: [], preview: null, acceptance: null } as never;
      }
      return {} as never;
    }),
    command: vi.fn(async () => ({
      ok: true,
      receipt: { command_id: "cmd-1", idempotency_key: "idem-1", status: 201, result: {} },
    })),
    submitSecret: vi.fn(async () => ({}) as never),
    refresh: vi.fn(async () => {}),
    refreshInbox: vi.fn(async () => {}),
    refreshStackHealth: vi.fn(async () => {}),
    refreshReceiptOperations: vi.fn(async () => {}),
    reloadProjects: vi.fn(async () => {}),
    selectProject: vi.fn(),
    retry: vi.fn(async () => ({ ok: true })),
    discardPending: vi.fn(),
    openPreview: vi.fn(async () => {}),
    closePreviews: vi.fn(),
    subscribeServiceLogs: vi.fn(async () => "sub-1"),
    unsubscribeServiceLogs: vi.fn(),
    unsubscribeStream: vi.fn(),
    clearError: vi.fn(),
    refreshSavedAccounts: vi.fn(async () => []),
    loginPassword: vi.fn(async () => ({ ok: true })),
    loginPairing: vi.fn(async () => ({ ok: true })),
    loginSavedAccount: vi.fn(async () => ({ ok: true })),
    removeSavedAccount: vi.fn(async () => {}),
    setAccountAutoLogin: vi.fn(async () => {}),
    cancelAutoLogin: vi.fn(async () => {}),
    switchToLoginPicker: vi.fn(async () => {}),
    disconnect: vi.fn(async () => {}),
    ...overrides,
  } as unknown as Hub;
}

function makeQueryMock(options: {
  verifications?: SourceVerificationView[];
  builds?: BuildListView["items"];
  acceptances?: SourceAcceptanceRecord[];
  releases?: ReleasePage;
  report?: TaskCompletionReport;
} = {}) {
  const repo = makeRepo();
  const revisions = makeRevisions();
  const catalog = makeModelCatalog();
  const verifications = options.verifications ?? makeSourceVerifications();
  const releases = options.releases ?? makeReleasesPage();

  return vi.fn(async (route: string) => {
    if (route.endsWith("/repositories")) return { items: [repo] } satisfies RepositoryListView;
    if (route.includes("/source-revisions")) return { items: revisions } satisfies SourceRevisionListView;
    if (route.endsWith("/model-configs")) return catalog;
    if (route.includes("/source-verifications")) return { items: verifications } satisfies SourceVerificationListView;
    if (route.includes("/releases")) return releases;
    if (route.includes("/builds")) return { items: options.builds ?? [] } satisfies BuildListView;
    if (route.includes("/source-acceptances")) return { items: options.acceptances ?? [] };
    if (route.endsWith("/targets")) return { items: [] };
    if (route.endsWith("/environments")) return { items: [] };
    if (route.endsWith("/completion-report") && options.report) return options.report;
    if (route.includes("/merge-queue")) {
      return {
        entries: [],
        candidates: [],
        selected_report_id: null,
        selected_build_operation_id: null,
        has_more_entries: false,
        has_more_candidates: false,
      } satisfies TaskMergeQueueView;
    }
    return {};
  }) as unknown as Hub["query"];
}

function makeTask(overrides: Partial<Task> = {}, workflowOverride?: Partial<TaskWorkflowPolicy>): Task {
  const wf: TaskWorkflowPolicy = { ...FULL_WORKFLOW, ...workflowOverride };
  return {
    task_id: "task-wf-01",
    project_id: "proj-demo",
    delivery_id: "deliv-wf-01",
    title: "重构退款校验逻辑",
    pinned: false,
    pinned_at: null,
    state: "active",
    version: 4,
    control_revision: 1,
    input_validity_revision: 2,
    declaration: {
      title: "重构退款校验逻辑",
      goal: "整理退款边界校验",
      requirement_ref: makeRef("requirement", "req-1"),
      acceptance_assets_ref: makeRef("acceptance_assets", "acc-1"),
      source_ref: {
        kind: "source",
        object_id: "repo-orders",
        revision: "a".repeat(40),
        authority: "projects",
        digest: "sha256:" + "c".repeat(64),
        digest_algorithm: "sha256",
      },
      source_prefix: null,
      target_branch: "refs/heads/main",
      budget: { amount: "15.00", currency: "USD" },
      resource_scope_ref: makeRef("policy", "res-1"),
      human_test_policy_ref: makeRef("policy", "ht-1"),
      workflow: wf,
    },
    latest_composition: null,
    cancellation: null,
    completion_report_id: null,
    input_status: "valid",
    ordinary_progress_closed: false,
    stage: "developing",
    attention: null,
    work_items: [
      {
        work_item_id: "wi-main",
        revision: 3,
        state: "submitted",
        required: true,
        goal: "修改退款服务",
        blocked_reason: null,
        accepted_input_set_ref: null,
        owner_session_id: "sess-1",
        waiting_for: [],
        submitted_candidate_id: "cand-frozen-01",
        dependency_candidates: {},
      },
    ],
    blockers: [],
    ...overrides,
  };
}

function makeTaskSummary(overrides: Partial<TaskSummaryItem> = {}, workflowOverride?: Partial<TaskWorkflowPolicy>): TaskSummaryItem {
  const wf: TaskWorkflowPolicy = { ...FULL_WORKFLOW, ...workflowOverride };
  return {
    task_id: "task-wf-01",
    project_id: "proj-demo",
    title: "重构退款校验逻辑",
    pinned: false,
    pinned_at: null,
    state: "active",
    version: 4,
    control_revision: 1,
    input_validity_revision: 2,
    input_status: "valid",
    ordinary_progress_closed: false,
    delivery_id: "deliv-wf-01",
    source_id: "repo-orders",
    source_branch: "refs/heads/main",
    target_branch: "refs/heads/main",
    stage: "developing",
    attention: null,
    workflow: wf,
    workflow_stages: ["start", "develop", "verify", "merge", "release"],
    cancellation: null,
    work_item_count: 1,
    subagent_count: 0,
    active_subagent_count: 0,
    changed_files_count: 3,
    lines_added: 45,
    lines_removed: 12,
    created_at: "2026-12-28T08:00:00Z",
    updated_at: "2026-12-28T09:00:00Z",
    ...overrides,
  };
}

function makeDelivery(overrides: Partial<DeliveryProgressView> = {}): DeliveryProgressView {
  return {
    project_id: "proj-demo",
    delivery_id: "deliv-wf-01",
    origin: "requirement",
    source_id: "repo-orders",
    source_revision_id: "srev-main-01",
    source_commit: "a".repeat(40),
    target_branch: "refs/heads/main",
    project_revision: 7,
    policy: makeProject().automation!.delivery_policy,
    workflow: FULL_WORKFLOW,
    workflow_stages: ["start", "develop", "verify", "merge", "release", "deploy"],
    binding_ids: ["bind-staging"],
    parent_delivery_id: null,
    incident_id: null,
    source_deployment_id: null,
    human_test_session_id: null,
    source_push_operation_id: null,
    task_id: "task-wf-01",
    task_state: "active",
    completion_report_id: null,
    merge_entry_id: null,
    merge_state: null,
    build_operation_id: null,
    build_step: null,
    configuration: null,
    final_check: null,
    release_check: null,
    release_id: null,
    release_valid: null,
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

beforeEach(() => {
  clearQueryCache();
  resetFlowRuntimeBridge();
});

afterEach(() => {
  cleanup();
  clearQueryCache();
  resetFlowRuntimeBridge();
});

describe("4 模式新建流程（NewTaskEmptyStage & CreateTaskModal）", () => {
  it("full 模式覆写交付终点为部署到指定环境时，在 CreateProjectTask 中正确提交 workflow 策略", async () => {
    const user = userEvent.setup();
    const command = vi.fn<Hub["command"]>(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-full-1",
        idempotency_key: "idem-full-1",
        status: 201,
        result: { task: { task_id: "task-full-01" } },
      },
    }));
    const onTaskCreated = vi.fn();
    const hub = makeHub({ query: makeQueryMock(), command });

    render(<NewTaskEmptyStage hub={hub} onTaskCreated={onTaskCreated} />);

    await waitFor(() => expect(screen.getByText("acme/order-service")).toBeInTheDocument());

    await user.click(screen.getByRole("radio", { name: /部署到指定环境/ }));
    await user.click(screen.getByRole("checkbox", { name: "prod" }));
    await user.type(screen.getByLabelText("任务需求描述"), "新增退款幂等保护并发布到生产环境");
    await user.click(screen.getByRole("button", { name: "开始构建" }));

    await waitFor(() => expect(command).toHaveBeenCalledTimes(1));
    const [route, payload] = command.mock.calls[0];
    expect(route).toBe("/api/projects/proj-demo/project-tasks");
    expect(payload?.workflow).toEqual({
      mode: "full",
      after_code: "merge",
      run_build: true,
      run_acceptance: true,
      release_mode: "deploy",
      deployment_binding_ids: ["bind-prod"],
    });
    expect(onTaskCreated).toHaveBeenCalledWith("task-full-01");
  });

  it("code_only 模式默认关闭人工测试并支持『直接合入』与『只留改动』两种提交策略", async () => {
    const user = userEvent.setup();
    const command = vi.fn<Hub["command"]>(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-code-1",
        idempotency_key: "idem-code-1",
        status: 201,
        result: { task: { task_id: "task-code-01" } },
      },
    }));
    const projectWithHumanTest = makeProject({
      automation: {
        ...makeProject().automation!,
        default_human_test: "required",
        default_human_test_skip_allowed: false,
      },
    });
    const hub = makeHub({ project: projectWithHumanTest, query: makeQueryMock(), command });

    render(<NewTaskEmptyStage hub={hub} onTaskCreated={vi.fn()} />);

    await waitFor(() => expect(screen.getByText("acme/order-service")).toBeInTheDocument());

    // 切到「只改代码」模式
    await user.click(screen.getByRole("tab", { name: /只改代码/ }));
    expect(screen.getByRole("button", { name: "开始改代码" })).toBeInTheDocument();

    // 默认「改完直接合入目标分支」
    await user.type(screen.getByLabelText("任务需求描述"), "整理工具函数并清理冗余注释");
    await user.click(screen.getByRole("button", { name: "开始改代码" }));

    await waitFor(() => expect(command).toHaveBeenCalledTimes(1));
    expect(command.mock.calls[0][1]).toMatchObject({
      human_test: "disabled",
      skip_allowed: false,
      workflow: {
        mode: "code_only",
        after_code: "merge",
        run_build: false,
        run_acceptance: false,
        release_mode: "manual",
        deployment_binding_ids: null,
      },
    });

    // 切换为「只留改动，暂不合入」
    await user.click(screen.getByRole("radio", { name: /只留改动，暂不合入/ }));
    await user.type(screen.getByLabelText("任务需求描述"), "草拟新的缓存分层方案供评审");
    await user.click(screen.getByRole("button", { name: "开始改代码" }));

    await waitFor(() => expect(command).toHaveBeenCalledTimes(2));
    expect(command.mock.calls[1][1]).toMatchObject({
      human_test: "disabled",
      workflow: {
        mode: "code_only",
        after_code: "keep_candidate",
        run_build: false,
        run_acceptance: false,
        release_mode: "manual",
        deployment_binding_ids: null,
      },
    });
  });

  it("test_only 模式无需需求输入，支持 3 种测试提交、查看 Markdown 报告与一键转入发布", async () => {
    const user = userEvent.setup();
    const command = vi.fn<Hub["command"]>(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-test-1",
        idempotency_key: "idem-test-1",
        status: 202,
        result: { verification_id: "srcver-new-01" },
      },
    }));
    const hub = makeHub({ query: makeQueryMock(), command });

    render(<NewTaskEmptyStage hub={hub} onTaskCreated={vi.fn()} />);

    await user.click(screen.getByRole("tab", { name: /只测试/ }));
    expect(screen.queryByLabelText("任务需求描述")).not.toBeInTheDocument();

    // 等待提交和历史记录加载
    await waitFor(() => expect(screen.getByText(/审查 12 个文件/)).toBeInTheDocument());

    // 1. 提交 commands 模式
    await user.click(screen.getByRole("radio", { name: /自定义测试命令/ }));
    await user.type(screen.getByLabelText("自定义测试命令"), "pytest -q{enter}npm run lint");
    await user.click(screen.getByRole("button", { name: "开始测试" }));

    await waitFor(() => expect(command).toHaveBeenCalledTimes(1));
    expect(command.mock.calls[0][0]).toBe("/api/projects/proj-demo/source-verifications");
    expect(command.mock.calls[0][1]).toEqual({
      source_revision_id: "srev-main-01",
      mode: "commands",
      commands: ["pytest -q", "npm run lint"],
    });

    // 2. 提交 ai_review 模式
    await user.click(screen.getByRole("radio", { name: /AI 只读代码审查/ }));
    await user.type(screen.getByLabelText("审查关注点"), "排查鉴权与越权风险");
    await user.selectOptions(screen.getByLabelText("审查模型"), "cfg-gpt");
    await user.click(screen.getByRole("button", { name: "开始测试" }));

    await waitFor(() => expect(command).toHaveBeenCalledTimes(2));
    expect(command.mock.calls[1][1]).toEqual({
      source_revision_id: "srev-main-01",
      mode: "ai_review",
      prompt: "排查鉴权与越权风险",
      model_config_id: "cfg-gpt",
    });

    // 3. 展开查看 Markdown 报告弹窗
    await user.click(screen.getByRole("button", { name: "查看报告" }));
    expect(await screen.findByText("未发现高危权限绕过问题。")).toBeInTheDocument();
    const closeBtns = screen.getAllByRole("button", { name: "关闭" });
    await user.click(closeBtns[closeBtns.length - 1]);

    // 4. 点击通过记录的「拿这个提交去发布」切换到只发布模式
    await user.click(screen.getByRole("button", { name: "拿这个提交去发布" }));
    expect(screen.getByRole("tab", { name: /只发布/ })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText(/已关联通过的源码验收记录/)).toBeInTheDocument();
  });

  it("release_only 模式支持从源码提交打包（stop_after=release）与从已有版本部署并自动打开交付抽屉", async () => {
    const user = userEvent.setup();
    const nav = makeNav();
    const command = vi.fn<Hub["command"]>(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-deliv-1",
        idempotency_key: "idem-deliv-1",
        status: 202,
        result: { delivery_id: "deliv-direct-01" },
      },
    }));
    const hub = makeHub({ query: makeQueryMock(), command });

    render(<NewTaskEmptyStage hub={hub} nav={nav} onTaskCreated={vi.fn()} />);

    await user.click(screen.getByRole("tab", { name: /只发布/ }));
    expect(screen.queryByLabelText("任务需求描述")).not.toBeInTheDocument();

    // 等待默认源码提交加载
    await waitFor(() => {
      const select = screen.getByLabelText("发布源码提交") as HTMLSelectElement;
      expect(select.value).toBe("srev-main-01");
    });

    // 1. 只打包到版本库（不部署）+ 勾选默认自动跑验收
    await user.click(screen.getByRole("radio", { name: /只打包到版本库/ }));
    const packBtn = screen.getByRole("button", { name: "立即打包" });
    await user.click(packBtn);

    await waitFor(() => expect(command).toHaveBeenCalledTimes(1));
    expect(command.mock.calls[0][0]).toBe("/api/projects/proj-demo/deliveries");
    expect(command.mock.calls[0][1]).toEqual({
      source_revision_id: "srev-main-01",
      stop_after: "release",
      auto_run_acceptance: true,
    });
    expect(nav.openDelivery).toHaveBeenCalledWith("deliv-direct-01");

    // 2. 切到「从已有版本」并指定 prod 环境部署
    await user.click(screen.getByRole("radio", { name: /从已有版本/ }));
    await waitFor(() => {
      const select = screen.getByLabelText("选择已有发布版本") as HTMLSelectElement;
      expect(select.value).toBe("rel-v2");
    });
    await user.click(screen.getByRole("checkbox", { name: "prod" }));
    await user.click(screen.getByRole("button", { name: "立即发布" }));

    await waitFor(() => expect(command).toHaveBeenCalledTimes(2));
    expect(command.mock.calls[1][1]).toEqual({
      release_id: "rel-v2",
      stop_after: "deploy",
      binding_ids: ["bind-prod"],
    });
  });

  it("CreateTaskModal 表单模式同步支持只改代码与交付终点策略", async () => {
    const user = userEvent.setup();
    const command = vi.fn<Hub["command"]>(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-modal-1",
        idempotency_key: "idem-modal-1",
        status: 201,
        result: { task_id: "task-modal-01" },
      },
    }));
    const close = vi.fn();
    const onCreated = vi.fn();
    const hub = makeHub({ query: makeQueryMock(), command });

    render(<CreateTaskModal hub={hub} close={close} onCreated={onCreated} />);

    await waitFor(() => expect(screen.getByLabelText("需求标题")).toBeInTheDocument());
    await user.click(screen.getByRole("tab", { name: "只改代码" }));
    await user.type(screen.getByLabelText("需求标题"), "补充日志脱敏");
    await user.type(screen.getByLabelText("需求描述"), "过滤敏感请求头字段");
    await user.click(screen.getByRole("button", { name: "开始改代码" }));

    await waitFor(() => expect(command).toHaveBeenCalledTimes(1));
    expect(command.mock.calls[0][1]).toMatchObject({
      title: "补充日志脱敏",
      human_test: "disabled",
      workflow: {
        mode: "code_only",
        after_code: "merge",
        run_build: false,
        run_acceptance: false,
        release_mode: "manual",
        deployment_binding_ids: null,
      },
    });
    expect(onCreated).toHaveBeenCalledWith("task-modal-01");
  });
});

describe("keep_candidate 结单卡片（TaskInlineCards）", () => {
  const inputSetRef = makeRef("input_set", "iset-01", "1");

  const keepTask = makeTask(
    {
      state: "active",
      attention: {
        kind: "human_decision",
        code: "candidate_kept_for_review",
        summary: "代码候选已冻结就绪，按当前流程策略未自动加入合并队列。",
        next_action: "确认完成任务或改为合入主分支。",
      },
    },
    { mode: "code_only", after_code: "keep_candidate", run_build: false, run_acceptance: false, release_mode: "manual" },
  );

  const keepMergeView: TaskMergeQueueView = {
    entries: [],
    candidates: [
      {
        binding: {
          workspace_id: "ws-keep-01",
          project_id: "proj-demo",
          task_id: "task-wf-01",
          work_item_id: "wi-main",
          owner_user_id: "user-admin",
          source_id: "repo-orders",
          source_revision: 1,
          source_revision_id: "srev-main-01",
          base_commit: "a".repeat(40),
          workspace_revision: 2,
          write_generation: 1,
        },
        source_revision_id: "srev-main-01",
        candidate_kind: "workspace_candidate",
        candidate_id: "cand-frozen-01",
        candidate_commit: "f".repeat(40),
        parent_commit: "a".repeat(40),
        storage_id: "store-cand-01",
        manifest_digest: "sha256:" + "f".repeat(64),
        freeze_operation_id: "op-freeze-01",
      },
    ],
    selected_report_id: null,
    selected_build_operation_id: null,
    has_more_entries: false,
    has_more_candidates: false,
  };

  it("点击「确认完成任务」顺序调用 work-items/accept(candidate_only: true) 与 complete", async () => {
    const user = userEvent.setup();
    const calls: Array<{ route: string; body: Record<string, unknown> | undefined }> = [];
    const command = vi.fn<Hub["command"]>(async (route, body) => {
      calls.push({ route, body });
      if (route.endsWith("/work-items/accept")) {
        return {
          ok: true,
          receipt: {
            command_id: "cmd-acc",
            idempotency_key: "idem-acc",
            status: 200,
            result: { version: 5, control_revision: 1, input_validity_revision: 2 },
          },
        };
      }
      return {
        ok: true,
        receipt: {
          command_id: "cmd-comp",
          idempotency_key: "idem-comp",
          status: 200,
          result: { state: "completed", version: 6, control_revision: 2, input_validity_revision: 2 },
        },
      };
    });
    const postRead = vi.fn(async (route: string) => {
      if (route === "/api/workspaces/ws-keep-01/editor") {
        return {
          input_set_ref: inputSetRef,
          binding: keepMergeView.candidates[0].binding,
          manifest_digest: "sha256:" + "f".repeat(64),
          file: null,
          content_utf8: null,
        } satisfies WorkspaceEditorView;
      }
      return {};
    }) as unknown as Hub["postRead"];
    const query = vi.fn(async (route: string) => {
      if (route === "/api/tasks/task-wf-01") return keepTask;
      return {};
    }) as unknown as Hub["query"];
    const hub = makeHub({ command, postRead, query });

    render(
      <TaskInlineCards
        hub={hub}
        task={keepTask}
        reports={[]}
        humanTests={[]}
        mergeView={keepMergeView}
        acceptableWorkItems={[]}
        nav={makeNav()}
        onOpenTakeover={vi.fn()}
        onOpenVerification={vi.fn()}
        onOpenHumanTest={vi.fn()}
        onOpenCompletionReport={vi.fn()}
        onAcceptWorkItem={vi.fn()}
      />,
    );

    expect(screen.getByText("改动已准备好（仅保留改动模式）")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "确认完成任务" }));

    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[0].route).toBe("/api/tasks/task-wf-01/work-items/accept");
    expect(calls[0].body).toEqual({
      expected_version: 4,
      expected_control_revision: 1,
      expected_input_validity_revision: 2,
      work_item_id: "wi-main",
      expected_work_item_revision: 3,
      expected_candidate_id: "cand-frozen-01",
      candidate_only: true,
      input_set_ref: inputSetRef,
    });
    expect(calls[1].route).toBe("/api/tasks/task-wf-01/complete");
    expect(calls[1].body).toEqual({
      expected_version: 5,
      expected_control_revision: 1,
      expected_input_validity_revision: 2,
    });
  });

  it("点击「改为合入主分支」调用 POST /api/tasks/{id}/merge-queue", async () => {
    const user = userEvent.setup();
    const command = vi.fn<Hub["command"]>(async () => ({
      ok: true,
      receipt: { command_id: "cmd-mq", idempotency_key: "idem-mq", status: 202, result: { entry_id: "mq-new-01" } },
    }));
    const query = vi.fn(async (route: string) => (route === "/api/tasks/task-wf-01" ? keepTask : {})) as unknown as Hub["query"];
    const hub = makeHub({ command, query });

    render(
      <TaskInlineCards
        hub={hub}
        task={keepTask}
        reports={[]}
        humanTests={[]}
        mergeView={keepMergeView}
        acceptableWorkItems={[]}
        nav={makeNav()}
        onOpenTakeover={vi.fn()}
        onOpenVerification={vi.fn()}
        onOpenHumanTest={vi.fn()}
        onOpenCompletionReport={vi.fn()}
        onAcceptWorkItem={vi.fn()}
      />,
    );

    await user.click(screen.getByRole("button", { name: "改为合入主分支" }));

    await waitFor(() => expect(command).toHaveBeenCalledTimes(1));
    expect(command.mock.calls[0][0]).toBe("/api/tasks/task-wf-01/merge-queue");
    expect(command.mock.calls[0][1]).toEqual({
      expected_version: 4,
      expected_control_revision: 1,
      expected_input_validity_revision: 2,
      candidate_id: "cand-frozen-01",
    });
  });
});

describe("动态进度条与下一步快捷衔接", () => {
  it("PipelineStrip 按 workflow_stages 动态渲染步骤数量与模式徽章，缺失字段时回退 5 步", () => {
    const pipelines: InboxPipelineItem[] = [
      {
        task_id: "t-code-merge",
        delivery_id: "deliv-1",
        title: "快速修复校验函数",
        state: "active",
        stage: "merging",
        step_index: 3,
        step_total: 3,
        workflow: {
          mode: "code_only",
          after_code: "merge",
          run_build: false,
          run_acceptance: false,
          release_mode: "manual",
          deployment_binding_ids: null,
        },
        workflow_stages: ["start", "develop", "merge"],
        progress_summary: "正在直接合入目标分支",
        work_item_total: 1,
        work_item_done: 1,
      },
      {
        task_id: "t-legacy",
        delivery_id: null,
        title: "历史五步任务",
        state: "active",
        stage: "developing",
        step_index: 2,
        step_total: 5,
        workflow: FULL_WORKFLOW,
        workflow_stages: [],
        progress_summary: "正在开发",
        work_item_total: 1,
        work_item_done: 0,
      },
    ];

    render(<PipelineStrip pipelines={pipelines} nav={makeNav()} />);

    const codeCard = screen.getByRole("button", { name: /快速修复校验函数/ });
    expect(within(codeCard).getByText("只改代码")).toBeInTheDocument();
    expect(within(codeCard).getByLabelText("进度第 3 步，共 3 步")).toBeInTheDocument();
    expect(within(codeCard).queryByText("验收")).not.toBeInTheDocument();
    expect(within(codeCard).getByText("合入")).toBeInTheDocument();

    const legacyCard = screen.getByRole("button", { name: /历史五步任务/ });
    expect(within(legacyCard).getByLabelText("进度第 2 步，共 5 步")).toBeInTheDocument();
    expect(within(legacyCard).getByText("准备发布")).toBeInTheDocument();
  });

  it("TaskContextRail 对 code_only + merge 仅展示「开发 → 合入」，对 keep_candidate 仅展示「开发 → 候选」并提供快捷测试/发布按钮", async () => {
    const user = userEvent.setup();
    const hub = makeHub({ query: makeQueryMock() });
    const nav = makeNav();

    const codeMergeTask = makeTask(
      { state: "completed", stage: "done" },
      { mode: "code_only", after_code: "merge", run_build: false, run_acceptance: false, release_mode: "manual" },
    );
    const codeMergeSummary = makeTaskSummary(
      { state: "completed", stage: "done", workflow_stages: ["start", "develop", "merge"] },
      { mode: "code_only", after_code: "merge", run_build: false, run_acceptance: false, release_mode: "manual" },
    );

    const commonCallbacks = {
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
          task={codeMergeTask}
          summaryItem={codeMergeSummary}
          mergeView={null}
          reports={[]}
          reworkIssues={[]}
          humanTests={[]}
          delivery={makeDelivery({
            workflow: codeMergeTask.declaration.workflow,
            workflow_stages: ["start", "develop", "merge"],
          })}
          collapsed={false}
          isOverlay={false}
          starting={false}
          toggling={false}
          canOpenDiff
          nav={nav}
          {...commonCallbacks}
        />
      </UxModeProvider>,
    );

    const progressCard = screen.getByRole("region", { name: "交付、验收与人测进度" });
    const stepItems = within(progressCard).getAllByRole("listitem").map(el => el.textContent?.replace(/^\d+/, ""));
    expect(stepItems).toEqual(["开发", "合入"]);
    expect(within(progressCard).getByText("只改代码")).toBeInTheDocument();
    expect(within(progressCard).queryByText("验收")).not.toBeInTheDocument();
    expect(within(progressCard).queryByText("发布")).not.toBeInTheDocument();

    // 快捷按钮可打开独立测试弹窗
    await user.click(within(progressCard).getByRole("button", { name: "拿当前代码去测试" }));
    const quickDialog = await screen.findByRole("dialog", { name: "独立源码测试" });
    await user.click(within(quickDialog).getByRole("button", { name: "关闭" }));

    // keep_candidate 模式展示「开发 → 候选」
    const keepTask = makeTask(
      { state: "active", stage: "needs_attention" },
      { mode: "code_only", after_code: "keep_candidate", run_build: false, run_acceptance: false, release_mode: "manual" },
    );
    rerender(
      <UxModeProvider>
        <TaskContextRail
          hub={hub}
          task={keepTask}
          summaryItem={makeTaskSummary(
            { workflow_stages: ["start", "develop"] },
            { mode: "code_only", after_code: "keep_candidate", run_build: false, run_acceptance: false, release_mode: "manual" },
          )}
          mergeView={null}
          reports={[]}
          reworkIssues={[]}
          humanTests={[]}
          delivery={null}
          collapsed={false}
          isOverlay={false}
          starting={false}
          toggling={false}
          canOpenDiff
          nav={nav}
          {...commonCallbacks}
        />
      </UxModeProvider>,
    );

    const keepCard = screen.getByRole("region", { name: "交付、验收与人测进度" });
    const keepSteps = within(keepCard).getAllByRole("listitem").map(el => el.textContent?.replace(/^\d+/, ""));
    expect(keepSteps).toEqual(["开发", "候选"]);
    expect(within(keepCard).getByText("只留改动")).toBeInTheDocument();
  });

  it("单工作项 state=submitted 且 submitted_candidate_id=null、stage=awaiting_reply 时，第 1 步「开发」为 done 且展示快捷测试与发布按钮", () => {
    const hub = makeHub({ query: makeQueryMock() });
    const nav = makeNav();
    const commonCallbacks = {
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

    const submittedNoCandidateIdTask = makeTask({
      state: "active",
      stage: "awaiting_reply",
      work_items: [
        {
          work_item_id: "wi-single",
          revision: 2,
          state: "submitted",
          required: true,
          goal: "单工作项完成开发等待下一步",
          blocked_reason: null,
          accepted_input_set_ref: null,
          owner_session_id: "sess-1",
          waiting_for: [],
          submitted_candidate_id: null,
          dependency_candidates: {},
        },
      ],
    });

    const { rerender } = render(
      <UxModeProvider>
        <TaskContextRail
          hub={hub}
          task={submittedNoCandidateIdTask}
          summaryItem={makeTaskSummary({ state: "active", stage: "awaiting_reply" })}
          mergeView={null}
          reports={[]}
          reworkIssues={[]}
          humanTests={[]}
          delivery={null}
          collapsed={false}
          isOverlay={false}
          starting={false}
          toggling={false}
          canOpenDiff
          nav={nav}
          {...commonCallbacks}
        />
      </UxModeProvider>,
    );

    const progressCard = screen.getByRole("region", { name: "交付、验收与人测进度" });
    const steps = within(progressCard).getAllByRole("listitem");
    expect(steps[0]).toHaveTextContent("开发");
    expect(steps[0]).toHaveClass("ch-rail-step", "done");
    expect(steps[0]).not.toHaveClass("pending");
    expect(within(progressCard).getByRole("button", { name: "拿当前代码去测试" })).toBeInTheDocument();
    expect(within(progressCard).getByRole("button", { name: "拿当前代码去发布" })).toBeInTheDocument();

    // keep_candidate 模式下同样应把「开发」置为 done、「候选」置为 warn
    const keepSubmittedTask = makeTask(
      {
        state: "active",
        stage: "awaiting_reply",
        work_items: submittedNoCandidateIdTask.work_items,
      },
      { mode: "code_only", after_code: "keep_candidate", run_build: false, run_acceptance: false, release_mode: "manual" },
    );
    rerender(
      <UxModeProvider>
        <TaskContextRail
          hub={hub}
          task={keepSubmittedTask}
          summaryItem={makeTaskSummary(
            { state: "active", stage: "awaiting_reply", workflow_stages: ["start", "develop"] },
            { mode: "code_only", after_code: "keep_candidate", run_build: false, run_acceptance: false, release_mode: "manual" },
          )}
          mergeView={null}
          reports={[]}
          reworkIssues={[]}
          humanTests={[]}
          delivery={null}
          collapsed={false}
          isOverlay={false}
          starting={false}
          toggling={false}
          canOpenDiff
          nav={nav}
          {...commonCallbacks}
        />
      </UxModeProvider>,
    );

    const keepCard = screen.getByRole("region", { name: "交付、验收与人测进度" });
    const keepSteps = within(keepCard).getAllByRole("listitem");
    expect(keepSteps[0]).toHaveClass("ch-rail-step", "done");
    expect(keepSteps[1]).toHaveClass("ch-rail-step", "warn");
    expect(within(keepCard).getByRole("button", { name: "拿当前代码去测试" })).toBeInTheDocument();
    expect(within(keepCard).getByRole("button", { name: "拿当前代码去发布" })).toBeInTheDocument();
  });

  it("工作项 state=accepted 时同样判定为已提交候选；未提交且 awaiting_reply 时保持 pending 且隐藏快捷按钮", () => {
    const hub = makeHub({ query: makeQueryMock() });
    const nav = makeNav();
    const commonCallbacks = {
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

    const acceptedTask = makeTask({
      state: "active",
      stage: "awaiting_reply",
      work_items: [
        {
          work_item_id: "wi-accepted",
          revision: 3,
          state: "accepted",
          required: true,
          goal: "已验收工作项",
          blocked_reason: null,
          accepted_input_set_ref: null,
          owner_session_id: "sess-1",
          waiting_for: [],
          submitted_candidate_id: null,
          dependency_candidates: {},
        },
      ],
    });

    const { rerender } = render(
      <UxModeProvider>
        <TaskContextRail
          hub={hub}
          task={acceptedTask}
          summaryItem={makeTaskSummary({ state: "active", stage: "awaiting_reply" })}
          mergeView={null}
          reports={[]}
          reworkIssues={[]}
          humanTests={[]}
          delivery={null}
          collapsed={false}
          isOverlay={false}
          starting={false}
          toggling={false}
          canOpenDiff
          nav={nav}
          {...commonCallbacks}
        />
      </UxModeProvider>,
    );

    const acceptedCard = screen.getByRole("region", { name: "交付、验收与人测进度" });
    expect(within(acceptedCard).getAllByRole("listitem")[0]).toHaveClass("ch-rail-step", "done");
    expect(within(acceptedCard).getByRole("button", { name: "拿当前代码去测试" })).toBeInTheDocument();
    expect(within(acceptedCard).getByRole("button", { name: "拿当前代码去发布" })).toBeInTheDocument();

    const unsubmittedTask = makeTask({
      state: "active",
      stage: "awaiting_reply",
      work_items: [
        {
          work_item_id: "wi-running",
          revision: 1,
          state: "running",
          required: true,
          goal: "尚未提交代码候选",
          blocked_reason: null,
          accepted_input_set_ref: null,
          owner_session_id: "sess-1",
          waiting_for: [],
          submitted_candidate_id: null,
          dependency_candidates: {},
        },
      ],
    });

    rerender(
      <UxModeProvider>
        <TaskContextRail
          hub={hub}
          task={unsubmittedTask}
          summaryItem={makeTaskSummary({ state: "active", stage: "awaiting_reply" })}
          mergeView={null}
          reports={[]}
          reworkIssues={[]}
          humanTests={[]}
          delivery={null}
          collapsed={false}
          isOverlay={false}
          starting={false}
          toggling={false}
          canOpenDiff
          nav={nav}
          {...commonCallbacks}
        />
      </UxModeProvider>,
    );

    const pendingCard = screen.getByRole("region", { name: "交付、验收与人测进度" });
    expect(within(pendingCard).getAllByRole("listitem")[0]).toHaveClass("ch-rail-step", "pending");
    expect(within(pendingCard).queryByRole("button", { name: "拿当前代码去测试" })).not.toBeInTheDocument();
    expect(within(pendingCard).queryByRole("button", { name: "拿当前代码去发布" })).not.toBeInTheDocument();
  });

  it("DeliveryProgress 按 workflow_stages 裁剪未勾选阶段；CompletionReportView 对 merged_code_only 展示直白说明与快捷入口", async () => {
    const user = userEvent.setup();
    const hub = makeHub({
      query: makeQueryMock({
        report: {
          report_id: "rep-comp-01",
          task_id: "task-wf-01",
          completion_command: {} as TaskCompletionReport["completion_command"],
          committed_version: 6,
          committed_control_revision: 2,
          committed_at_utc: "2026-12-28T09:30:00Z",
          basis: {
            requirement_ref: makeRef("requirement", "req-1"),
            acceptance_assets_ref: makeRef("acceptance_assets", "acc-1"),
            final_candidate_ref: makeRef("candidate", "cand-1"),
            integrated_source_ref: makeRef("source", "srev-main-01", "a".repeat(40)),
            input_set_ref: makeRef("input_set", "iset-1"),
            input_validity_revision: 2,
            required_check_ids: ["code_merged"],
            required_evidence_refs: [],
            human_test: {
              policy_ref: makeRef("policy", "ht-1"),
              is_completion_gate: false,
              policy_current: true,
              skip_allowed: false,
              session_id: null,
              conclusion: null,
              concluded_by: null,
              concluded_at_utc: null,
              conclusion_evidence_ref: null,
              authorized_human_conclusion: false,
              applicable_to_final_input: true,
              skip_reason: null,
            },
            workflow_mode: "code_only",
            completion_stage: "merged_code_only",
          },
        },
      }),
    });
    const nav = makeNav();

    // 1. DeliveryProgress: stop_after="release" 不展示运行监测与部署上线
    const packOnlyDelivery = makeDelivery({
      origin: "source_revision",
      workflow: null,
      workflow_stages: ["verify", "release"],
      binding_ids: [],
      release_id: "rel-v2",
      release_valid: true,
    });
    render(
      <UxModeProvider>
        <DeliveryProgress hub={hub} delivery={packOnlyDelivery} nav={nav} />
      </UxModeProvider>,
    );

    expect(screen.getByText("1. 构建与验收")).toBeInTheDocument();
    expect(screen.getByText("2. 打包版本")).toBeInTheDocument();
    expect(screen.queryByText(/运行监测/)).not.toBeInTheDocument();
    expect(screen.getByText("只打包不部署")).toBeInTheDocument();

    cleanup();

    // 2. CompletionReportView: merged_code_only
    const mergedCodeTask = makeTask(
      { state: "completed", stage: "done", completion_report_id: "rep-comp-01" },
      { mode: "code_only", after_code: "merge", run_build: false, run_acceptance: false, release_mode: "manual" },
    );
    render(
      <CompletionReportView
        hub={hub}
        task={mergedCodeTask}
        taskHasRelease={false}
        canPushRemote={false}
        pushingRemote={false}
        onOpenPushConfirm={vi.fn()}
        nav={nav}
      />,
    );

    expect(await screen.findByText("任务已完成（代码已合入分支）")).toBeInTheDocument();
    expect(screen.getByText(/跳过了镜像构建、自动验收和发布/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "去打包发布" }));
    expect(await screen.findByRole("dialog", { name: "直接发布 / 打包版本" })).toBeInTheDocument();
  });
});

describe("版本库直接发布与源码构建快捷入口（DeployHubPanel & ReleasePreparation）", () => {
  it("DeployHubPanel 版本库 Tab 提供「只测试代码」与「直接发布」按钮", async () => {
    const user = userEvent.setup();
    const hub = makeHub({ query: makeQueryMock() });
    const nav = makeNav();

    render(
      <UxModeProvider>
        <DeployHubPanel
          hub={hub}
          nav={nav}
          tab="releases"
          onBindEnvironment={vi.fn()}
          onDeployOther={vi.fn()}
          onCreateRelease={vi.fn()}
        />
      </UxModeProvider>,
    );

    expect(await screen.findByRole("button", { name: "只测试代码" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "直接发布" }));
    expect(await screen.findByRole("dialog", { name: "直接发布 / 打包版本" })).toBeInTheDocument();
  });

  it("ReleasePreparation 在已有源码提交缺少构建与验收时提供「立即发起构建」与「立即跑一次独立测试」", async () => {
    const user = userEvent.setup();
    const command = vi.fn<Hub["command"]>(async route => ({
      ok: true,
      receipt: {
        command_id: "cmd-rp",
        idempotency_key: "idem-rp",
        status: 202,
        result: route.endsWith("/source-verifications")
          ? { verification_id: "srcver-rp-01" }
          : { delivery_id: "deliv-rp-01", build_operation_id: "build-rp-01" },
      },
    }));
    const hub = makeHub({
      query: makeQueryMock({ builds: [], acceptances: [] }),
      command,
    });

    render(<ReleasePreparation hub={hub} setDraft={vi.fn()} />);

    await user.click(screen.getByRole("tab", { name: "已有源码提交构建" }));

    const buildBtn = await screen.findByRole("button", { name: "立即发起构建" });
    await user.click(buildBtn);
    await waitFor(() => expect(command).toHaveBeenCalledTimes(1));
    expect(command.mock.calls[0][0]).toBe("/api/projects/proj-demo/deliveries");
    expect(command.mock.calls[0][1]).toEqual({
      source_revision_id: "srev-main-01",
      stop_after: "release",
      auto_run_acceptance: false,
    });

    const testBtn = await screen.findByRole("button", { name: "立即跑一次独立测试" });
    await user.click(testBtn);
    await waitFor(() => expect(command).toHaveBeenCalledTimes(2));
    expect(command.mock.calls[1][0]).toBe("/api/projects/proj-demo/source-verifications");
    expect(command.mock.calls[1][1]).toEqual({
      source_revision_id: "srev-main-01",
      mode: "acceptance",
    });
  });
});
