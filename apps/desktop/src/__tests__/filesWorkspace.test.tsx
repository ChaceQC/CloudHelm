import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ProjectFilesPage, WorkspaceFilesPane } from "../components/files";
import { HumanWorkspaceEditor, type WorkspaceEditorView } from "../components/HumanWorkspaceEditor";
import { SourceImportSelector } from "../components/source-import/SourceImportSelector";
import { ConversationalWorkspace } from "../components/workspace/ConversationalWorkspace";
import { TaskThreadSidebar } from "../components/workspace/TaskThreadSidebar";
import { HubClock } from "../lib/hubTime";
import type { AppNavigation } from "../lib/navigation";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import { UxModeProvider } from "../lib/uxMode";
import { createTauriEventBus } from "../test/setup";
import type {
  AgentSessionTimelinePage,
  EngineeringRef,
  FileContentView,
  FileTreeView,
  FileUploadResult,
  ModelConfigCatalogView,
  Project,
  ProjectOverview,
  RepositoryListView,
  RepositoryView,
  SourceRevisionListView,
  Task,
  TaskAgentSessionSummary,
  TaskAgentSummary,
  WorkItemCapabilities,
  WorkspaceView,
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

const ALL_ACTIONS: ProjectOverview["available_actions"] = [
  "resource.read",
  "project.manage",
  "task.command",
  "task.cancel",
  "workspace.write",
  "operation.query",
];

function makeRef(kind: EngineeringRef["kind"], objectId: string, revision = "1"): EngineeringRef {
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

function createProject(overrides: Partial<Project> = {}): Project {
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
      default_deployment_binding_ids: [],
      delivery_policy: {
        target_branch: "refs/heads/main",
        default_resources: null,
        acceptance: "project",
        release: "manual",
        auto_deploy: false,
        monitoring: "environment",
        incident_actions: ["investigate"],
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

function createMockHub(overrides: Partial<Hub> = {}): Hub {
  const project = overrides.project === undefined ? createProject() : overrides.project;
  const availableActions = overrides.availableActions ?? ALL_ACTIONS;
  const overview: ProjectOverview | null = project
    ? {
        schema_revision: "overview-r1",
        stream_id: "stream-demo",
        cursor: 12,
        permission_revision: 3,
        captured_at: "2026-12-29T02:00:00Z",
        project,
        available_actions: availableActions as ProjectOverview["available_actions"],
        counts: {
          tasks_total: 1,
          tasks_active: 1,
          environments_total: 1,
          releases_total: 0,
          plans_total: 0,
          plans_pending_approval: 0,
          incidents_open: 0,
          config_todos_open: 0,
          human_tests_pending: 0,
        },
        environments: [],
      }
    : null;
  const writable = overrides.writable ?? true;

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
    environments: [],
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
    stackHealth: null,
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
    connectedLive: true,
    can: vi.fn((action: string) => writable && availableActions.includes(action)),
    whyCannot: vi.fn((action?: string) => {
      if (!writable) return "需保持实时连接状态才能写入";
      if (action && !availableActions.includes(action)) return `当前账号没有「${action}」权限`;
      return undefined;
    }),
    ...overrides,
  };
}

function createSampleRepo(overrides: Partial<RepositoryView> = {}): RepositoryView {
  return {
    repository_id: "repo-orders",
    project_id: "proj-demo",
    source_revision: 3,
    kind: "managed_bare",
    repository_url: "https://github.com/acme/order-service.git",
    credential_id: null,
    target_branch: "refs/heads/main",
    subdirectory: "",
    latest_source_revision_id: "srev-001",
    latest_commit: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
    source: {
      schema_revision: "workspace-git-r1",
      project_id: "proj-demo",
      source_id: "repo-orders",
      source_revision: 3,
      kind: "managed_bare",
      target_branch: "refs/heads/main",
      source_prefix: "",
      object_format: "sha1",
      access_mode: "read_write",
    },
    latest_commit_summary: {
      sha: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
      subject: "feat: 初始化订单服务",
      authored_at: "2026-12-29T01:00:00Z",
    },
    registered_at: "2026-12-28T01:00:00Z",
    updated_at: "2026-12-29T01:00:00Z",
    ...overrides,
  };
}

function createSampleTask(overrides: Partial<Task> = {}): Task {
  return {
    task_id: "task-01",
    project_id: "proj-demo",
    delivery_id: "deliv-01",
    title: "重构结算并发锁",
    pinned: false,
    pinned_at: null,
    state: "active",
    version: 5,
    control_revision: 2,
    input_validity_revision: 1,
    declaration: {
      title: "重构结算并发锁",
      goal: "确保结算接口在高并发下幂等安全",
      requirement_ref: makeRef("requirement", "req-01"),
      acceptance_assets_ref: makeRef("acceptance_assets", "acc-01"),
      source_ref: makeRef("source", "repo-orders", "a1b2c3d4e5f6"),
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
    stage: "developing",
    attention: null,
    work_items: [
      {
        work_item_id: "wi-main-01",
        revision: 2,
        state: "running",
        required: true,
        goal: "实现分布式锁",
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

function createSampleCaps(): WorkItemCapabilities {
  const cap = {
    available: true,
    reason: "ready",
    gate_phase: "none" as const,
    evidence_refs: [],
    runner_evidence_ref: null,
    policy_ref: null,
  };
  return {
    task_id: "task-01",
    work_item_id: "wi-main-01",
    work_item_revision: 2,
    authorization_revision: 1,
    prerequisites: [],
    managed_source: cap,
    build: cap,
    build_candidate_mutable_paths: ["src/**"],
    project_descriptor_kind: "compose",
    declared_test_suites: ["unit"],
    declared_lint_targets: ["lint"],
    formal_preview: cap,
    human_test: cap,
    human_test_skip_allowed: false,
  };
}

function createSampleAgentSummary(
  sessionState: TaskAgentSessionSummary["state"] = "idle",
  materialized = true,
): TaskAgentSummary {
  const defaultBudget = {
    currency: "USD" as const,
    budget_limit: "20.00",
    known_calculated_cost: "1.00",
    known_billed_cost: "1.00",
    effective_budget_cost: "1.00",
    remaining_budget: "19.00",
    unknown_request_count: 0,
    unknown_reserved_cost: "0.00",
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
        goal: "实现分布式锁",
        owner_session_id: "sess-main-01",
        blocked_reason: null,
        workspace_id: materialized ? "ws-main-01" : null,
        handoff_id: null,
        handoff_state: "agent_owned",
        materialization_operation_id: materialized ? "op-mat-01" : null,
        capabilities: createSampleCaps(),
        budget: defaultBudget,
      },
    ],
    sessions: [
      {
        session_id: "sess-main-01",
        version: 2,
        state: sessionState,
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
        last_context_tokens: 10000,
        last_context_window_tokens: 200000,
        last_output_tps: 40,
        last_metrics: null,
        cumulative_usage: {
          request_count: 1,
          known_usage_request_count: 1,
          unknown_usage_request_count: 0,
          input_tokens: 10000,
          cached_input_tokens: 0,
          cache_write_tokens: 0,
          output_tokens: 1000,
          total_tokens: 11000,
        },
        runs: sessionState === "running"
          ? [
              {
                run_id: "run-01",
                state: "running",
                request_count: 1,
                reserved_cost: "0.20",
                created_at: "2026-12-29T01:58:00Z",
                started_at: "2026-12-29T01:58:01Z",
                deadline_at: null,
                tool_protocol_revision: "named-r7",
                reason_code: null,
                handoff_summary: null,
                work_item_id: "wi-main-01",
                work_item_revision: 2,
              },
            ]
          : [],
      },
    ],
    waits: [],
    budget: defaultBudget,
    fees: {
      scope: "listed_runs",
      currency: "USD",
      known_calculated_cost: "1.00",
      known_billed_cost: "1.00",
      unknown_request_count: 0,
      unknown_reserved_cost: "0.00",
      effective_budget_cost: "1.00",
    },
    truncated: false,
  };
}

function createWorkspaceView(revision = 4): WorkspaceView {
  return {
    workspace: {
      schema_revision: "workspace-records-r1",
      binding: {
        workspace_id: "ws-main-01",
        project_id: "proj-demo",
        task_id: "task-01",
        work_item_id: "wi-main-01",
        owner_user_id: "user-linqing",
        source_id: "repo-orders",
        source_revision: 3,
        source_revision_id: "srev-001",
        base_commit: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
        workspace_revision: revision,
        write_generation: 2,
      },
      binding_digest: "sha256:binding-01",
      files: {
        binding: {
          workspace_id: "ws-main-01",
          project_id: "proj-demo",
          task_id: "task-01",
          work_item_id: "wi-main-01",
          owner_user_id: "user-linqing",
          source_id: "repo-orders",
          source_revision: 3,
          source_revision_id: "srev-001",
          base_commit: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
          workspace_revision: revision,
          write_generation: 2,
        },
        operation_id: "op-mat-01",
        storage_id: "store-ws-01",
        manifest_digest: "sha256:manifest-01",
        file_count: 4,
        total_bytes: 2048,
      },
      files_digest: "sha256:files-01",
      created_by_command_id: "cmd-01",
      authorization_decision_id: "auth-01",
      created_at: "2026-12-29T01:40:00Z",
    },
    task_version: 5,
    control_revision: 2,
    input_validity_revision: 1,
    work_item_revision: 2,
    work_item_state: "running",
    pending_operation_ids: [],
  };
}

describe("统一项目与工作区文件工作台测试", () => {
  beforeEach(() => {
    invokeMock.mockReset();
    invokeMock.mockResolvedValue({});
    tauriBus.clear();
    localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  describe("1. 项目文件页：懒加载目录树、筛选与 5 种格式预览切换", () => {
    it("按目录懒加载并缓存，刷新时清空重建；支持代码高亮查找、Markdown、图片安全预览、敏感文件拦截与二进制元数据", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const repo = createSampleRepo();
      const treeRequests: string[] = [];

      const rootTree: FileTreeView = {
        root_path: "",
        ref: "refs/heads/main",
        commit: repo.latest_commit,
        truncated: false,
        entries: [
          { name: "src", path: "src", kind: "directory", size_bytes: null, mode: "40000", is_sensitive: false, change_status: null },
          { name: "README.md", path: "README.md", kind: "file", size_bytes: 120, mode: "100644", is_sensitive: false, change_status: null },
          { name: "logo.svg", path: "logo.svg", kind: "file", size_bytes: 256, mode: "100644", is_sensitive: false, change_status: null },
          { name: ".env", path: ".env", kind: "file", size_bytes: 64, mode: "100644", is_sensitive: true, change_status: null },
          { name: "bundle.bin", path: "bundle.bin", kind: "file", size_bytes: 4096, mode: "100644", is_sensitive: false, change_status: null },
        ],
      };

      const srcTree: FileTreeView = {
        root_path: "src",
        ref: "refs/heads/main",
        commit: repo.latest_commit,
        truncated: false,
        entries: [
          { name: "app.ts", path: "src/app.ts", kind: "file", size_bytes: 88, mode: "100644", is_sensitive: false, change_status: null },
        ],
      };

      const fileMap: Record<string, FileContentView> = {
        "src/app.ts": {
          path: "src/app.ts",
          size_bytes: 88,
          sha256: "sha256:app-ts",
          mime_type: "text/typescript",
          preview_kind: "text",
          content_utf8: "export function greet(name: string) {\n  return `hello ${name}`;\n}\n",
          truncated: false,
          line_count: 3,
          is_editable: true,
          ref: "refs/heads/main",
          commit: repo.latest_commit,
          workspace_revision: null,
          write_generation: null,
        },
        "README.md": {
          path: "README.md",
          size_bytes: 120,
          sha256: "sha256:readme",
          mime_type: "text/markdown",
          preview_kind: "markdown",
          content_utf8: "# 订单中心文档\n\n支持在线预览与编辑。",
          truncated: false,
          line_count: 3,
          is_editable: true,
          ref: "refs/heads/main",
          commit: repo.latest_commit,
          workspace_revision: null,
          write_generation: null,
        },
        "logo.svg": {
          path: "logo.svg",
          size_bytes: 256,
          sha256: "sha256:logo",
          mime_type: "image/svg+xml",
          preview_kind: "image",
          content_utf8: null,
          truncated: false,
          line_count: null,
          is_editable: false,
          ref: "refs/heads/main",
          commit: repo.latest_commit,
          workspace_revision: null,
          write_generation: null,
        },
        ".env": {
          path: ".env",
          size_bytes: 64,
          sha256: null,
          mime_type: "application/octet-stream",
          preview_kind: "sensitive",
          content_utf8: null,
          truncated: false,
          line_count: null,
          is_editable: false,
          ref: "refs/heads/main",
          commit: repo.latest_commit,
          workspace_revision: null,
          write_generation: null,
        },
        "bundle.bin": {
          path: "bundle.bin",
          size_bytes: 4096,
          sha256: "sha256:deadbeef1234567890",
          mime_type: "application/octet-stream",
          preview_kind: "binary",
          content_utf8: null,
          truncated: false,
          line_count: null,
          is_editable: false,
          ref: "refs/heads/main",
          commit: repo.latest_commit,
          workspace_revision: null,
          write_generation: null,
        },
      };

      invokeMock.mockImplementation(async (cmd: unknown, args: unknown) => {
        if (cmd === "hub_fetch_binary_preview") {
          return {
            content_type: "image/svg+xml",
            base64: "PHN2Zz48L3N2Zz4=",
            size_bytes: 256,
          };
        }
        if (cmd === "hub_download_file") {
          return { cancelled: false, saved_path: "C:\\Downloads\\bundle.bin", bytes_written: 4096 };
        }
        return args;
      });

      const queryMock = vi.fn(async (route: string) => {
        if (route === "/api/projects/proj-demo/repositories") {
          return { items: [repo] } satisfies RepositoryListView;
        }
        if (route.startsWith("/api/projects/proj-demo/source-revisions")) {
          return { items: [] } satisfies SourceRevisionListView;
        }
        if (route === "/api/projects/proj-demo/repositories/repo-orders/tree") {
          treeRequests.push(route);
          return rootTree;
        }
        if (route === "/api/projects/proj-demo/repositories/repo-orders/tree?path=src") {
          treeRequests.push(route);
          return srcTree;
        }
        if (route.startsWith("/api/projects/proj-demo/repositories/repo-orders/file?")) {
          const parsed = new URL(`http://local${route}`);
          const path = parsed.searchParams.get("path") ?? "";
          if (fileMap[path]) return fileMap[path];
        }
        throw new Error(`Unexpected query: ${route}`);
      });

      const hub = createMockHub({ query: queryMock as Hub["query"] });

      render(
        <HubClock value={hub.now}>
          <ProjectFilesPage hub={hub} nav={nav} />
        </HubClock>,
      );

      // 初始仅加载根目录，未提前拉取 src 子目录
      expect(await screen.findByText("README.md")).toBeInTheDocument();
      expect(treeRequests).toEqual(["/api/projects/proj-demo/repositories/repo-orders/tree"]);

      // 点击 src 才懒加载，收起再展开命中缓存不再重复请求
      await user.click(screen.getByRole("button", { name: /^src$/ }));
      expect(await screen.findByText("app.ts")).toBeInTheDocument();
      expect(treeRequests.filter(r => r.includes("path=src"))).toHaveLength(1);

      await user.click(screen.getByRole("button", { name: /^src$/ }));
      await user.click(screen.getByRole("button", { name: /^src$/ }));
      expect(treeRequests.filter(r => r.includes("path=src"))).toHaveLength(1);

      // 1) 代码文件预览 + 关键词查找高亮
      await user.click(screen.getByRole("button", { name: /^app\.ts$/ }));
      expect(await screen.findByText(/export/)).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "查找" }));
      await user.type(screen.getByLabelText("在文件内查找关键词"), "greet");
      expect(screen.getByText("找到 1 处匹配")).toBeInTheDocument();

      // 2) Markdown 渲染预览与源码切换
      await user.click(screen.getByRole("button", { name: /^README\.md$/ }));
      expect(await screen.findByRole("heading", { name: "订单中心文档" })).toBeInTheDocument();
      await user.click(screen.getByRole("tab", { name: "源码" }));
      expect(document.querySelector(".ch-file-code-pre")?.textContent).toContain("# 订单中心文档");

      // 3) 图片文件走 fetchBinaryPreview 并以 <img> data URI 渲染，严禁内联 SVG HTML
      await user.click(screen.getByRole("button", { name: /^logo\.svg$/ }));
      const img = await screen.findByRole("img", { name: "logo.svg" });
      expect(img).toHaveAttribute("src", "data:image/svg+xml;base64,PHN2Zz48L3N2Zz4=");
      expect(invokeMock).toHaveBeenCalledWith(
        "hub_fetch_binary_preview",
        expect.objectContaining({
          route: "/api/projects/proj-demo/repositories/repo-orders/raw?path=logo.svg",
          generation: "gen-main",
        }),
      );

      // 4) 敏感文件拦截并提供跳转「发布与环境」
      await user.click(screen.getByRole("button", { name: /^\.env$/ }));
      expect(await screen.findByText("此文件属于敏感文件，不可在线预览或打包下载")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "前往发布与环境管理密钥与配置" }));
      expect(nav.openDeploy).toHaveBeenCalledTimes(1);

      // 5) 二进制文件展示元信息与下载到本地
      await user.click(screen.getByRole("button", { name: /^bundle\.bin$/ }));
      expect(await screen.findByText("二进制文件，不支持在线文本预览")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "下载到本地" }));
      await waitFor(() => {
        expect(invokeMock).toHaveBeenCalledWith(
          "hub_download_file",
          expect.objectContaining({
            route: "/api/projects/proj-demo/repositories/repo-orders/raw?path=bundle.bin&download=1",
            suggestedFilename: "bundle.bin",
          }),
        );
      });

      // 6) 文件名快速过滤 + 刷新清空缓存重建
      const filterInput = screen.getByLabelText("筛选文件名");
      const fileTree = screen.getByRole("tree", { name: "文件目录树" });
      await user.type(filterInput, "README");
      expect(within(fileTree).getByText("README.md")).toBeInTheDocument();
      expect(within(fileTree).queryByText("bundle.bin")).not.toBeInTheDocument();
      await user.click(screen.getByLabelText("清除文件筛选"));

      const beforeRefreshCount = treeRequests.length;
      await user.click(screen.getByLabelText("刷新目录树"));
      await waitFor(() => {
        expect(treeRequests.length).toBeGreaterThan(beforeRefreshCount);
      });
    });
  });

  describe("2. 项目文件在线保存、新建、重命名、删除与原生上传下载", () => {
    it("支持在线编辑保存（POST .../changes）、新建文件夹、重命名、删除、批量上传进度条与 ZIP 下载", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const repo = createSampleRepo();

      let currentContent = "const version = 1;\n";
      const rootTree: FileTreeView = {
        root_path: "",
        ref: "refs/heads/main",
        commit: repo.latest_commit,
        truncated: false,
        entries: [
          { name: "src", path: "src", kind: "directory", size_bytes: null, mode: "40000", is_sensitive: false, change_status: null },
          { name: "index.ts", path: "index.ts", kind: "file", size_bytes: 19, mode: "100644", is_sensitive: false, change_status: null },
        ],
      };

      const commandMock = vi.fn(async (_route: string, body: Record<string, unknown>) => {
        if (body.action === "write" && typeof body.content_utf8 === "string") {
          currentContent = body.content_utf8;
        }
        return {
          ok: true,
          receipt: {
            command_id: "cmd-change-01",
            idempotency_key: "idem-01",
            status: 200,
            result: {
              source_id: "repo-orders",
              branch: "refs/heads/main",
              previous_commit: repo.latest_commit,
              commit: "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
              source_revision_id: "srev-002",
              changed_paths: [String(body.path ?? "")],
            },
          },
        };
      });

      const queryMock = vi.fn(async (route: string) => {
        if (route === "/api/projects/proj-demo/repositories") return { items: [repo] };
        if (route.startsWith("/api/projects/proj-demo/source-revisions")) return { items: [] };
        if (route === "/api/projects/proj-demo/repositories/repo-orders/tree") return rootTree;
        if (route.startsWith("/api/projects/proj-demo/repositories/repo-orders/file?")) {
          return {
            path: "index.ts",
            size_bytes: currentContent.length,
            sha256: "sha256:idx",
            mime_type: "text/typescript",
            preview_kind: "text",
            content_utf8: currentContent,
            truncated: false,
            line_count: 1,
            is_editable: true,
            ref: "refs/heads/main",
            commit: repo.latest_commit,
            workspace_revision: null,
            write_generation: null,
          } satisfies FileContentView;
        }
        throw new Error(`Unexpected query: ${route}`);
      });

      invokeMock.mockImplementation(async (cmd: unknown, rawArgs: unknown) => {
        if (cmd === "hub_pick_and_upload_files") {
          const args = rawArgs as { transferId?: string };
          act(() => {
            tauriBus.emit("cloudhelm://file-transfer-progress", {
              transfer_id: args.transferId ?? "upload-1",
              direction: "upload",
              phase: "uploading",
              sent_bytes: 512,
              total_bytes: 1024,
              current_file: "docs/spec.md",
              files_count: 2,
            });
          });
          return {
            cancelled: false,
            status: 200,
            body: {
              uploaded_paths: ["docs/spec.md", "docs/logo.png"],
              skipped_paths: [".env"],
              total_bytes: 1024,
              commit: "cccccccccccccccccccccccccccccccccccccccc",
              source_revision_id: "srev-003",
              source_id: "repo-orders",
              workspace_revision: null,
            } satisfies FileUploadResult,
          };
        }
        if (cmd === "hub_download_file") {
          return { cancelled: false, saved_path: "C:\\Downloads\\repo.zip", bytes_written: 2048 };
        }
        return {};
      });

      const hub = createMockHub({
        query: queryMock as Hub["query"],
        command: commandMock as Hub["command"],
      });

      render(
        <HubClock value={hub.now}>
          <ProjectFilesPage hub={hub} nav={nav} />
        </HubClock>,
      );

      // 在线编辑并带 commit_message 保存
      await user.click(await screen.findByRole("button", { name: /^index\.ts$/ }));
      await user.click(await screen.findByRole("button", { name: "编辑" }));
      const textarea = screen.getByLabelText("编辑文件内容 index.ts");
      await user.clear(textarea);
      await user.type(textarea, "const version = 2;\n");
      await user.type(screen.getByLabelText("提交说明（可选）"), "chore: 升级版本号");
      await user.click(screen.getByRole("button", { name: "保存" }));

      await waitFor(() => {
        expect(commandMock).toHaveBeenCalledWith(
          "/api/projects/proj-demo/repositories/repo-orders/changes",
          expect.objectContaining({
            action: "write",
            path: "index.ts",
            content_utf8: "const version = 2;\n",
            commit_message: "chore: 升级版本号",
            branch: "refs/heads/main",
            expected_commit: repo.latest_commit,
          }),
          "POST",
          expect.any(Object),
        );
      });

      // 新建文件夹
      await user.click(screen.getByRole("button", { name: "新建文件夹" }));
      const mkdirDialog = screen.getByRole("dialog", { name: "新建文件夹" });
      await user.type(within(mkdirDialog).getByLabelText("文件夹名称或相对路径"), "docs/adr");
      await user.click(within(mkdirDialog).getByRole("button", { name: "确认创建" }));
      await waitFor(() => {
        expect(commandMock).toHaveBeenCalledWith(
          "/api/projects/proj-demo/repositories/repo-orders/changes",
          expect.objectContaining({ action: "mkdir", path: "docs/adr" }),
          "POST",
          expect.any(Object),
        );
      });

      // 通过行操作菜单重命名与删除
      await user.click(screen.getByLabelText("更多操作：index.ts"));
      await user.click(screen.getByRole("menuitem", { name: "重命名" }));
      const renameDialog = screen.getByRole("dialog", { name: "重命名 / 移动" });
      const newPathInput = within(renameDialog).getByLabelText("新路径");
      await user.clear(newPathInput);
      await user.type(newPathInput, "src/index.ts");
      await user.click(within(renameDialog).getByRole("button", { name: "确认重命名" }));
      await waitFor(() => {
        expect(commandMock).toHaveBeenCalledWith(
          "/api/projects/proj-demo/repositories/repo-orders/changes",
          expect.objectContaining({ action: "rename", path: "index.ts", new_path: "src/index.ts" }),
          "POST",
          expect.any(Object),
        );
      });

      await user.click(screen.getByLabelText("更多操作：index.ts"));
      await user.click(screen.getByRole("menuitem", { name: "删除" }));
      const deleteDialog = screen.getByRole("dialog", { name: "确认删除此文件？" });
      await user.click(within(deleteDialog).getByRole("button", { name: "确认删除" }));
      await waitFor(() => {
        expect(commandMock).toHaveBeenCalledWith(
          "/api/projects/proj-demo/repositories/repo-orders/changes",
          expect.objectContaining({ action: "delete", path: "index.ts" }),
          "POST",
          expect.any(Object),
        );
      });

      // 上传文件 + 展示上传完成摘要（写入数与跳过数）
      await user.click(screen.getByRole("button", { name: "上传文件" }));
      await waitFor(() => {
        expect(invokeMock).toHaveBeenCalledWith(
          "hub_pick_and_upload_files",
          expect.objectContaining({
            route: "/api/projects/proj-demo/repositories/repo-orders/files/upload",
            pickMode: "files",
          }),
        );
      });
      expect(await screen.findByText(/上传完成：已写入 2 个文件，跳过 1 个/)).toBeInTheDocument();

      // 上传压缩包弹窗：取消勾选「直接解压到当前目录」保留压缩包
      await user.click(screen.getByRole("button", { name: "上传压缩包" }));
      const archiveDialog = screen.getByRole("dialog", { name: "上传压缩包" });
      const extractCheckbox = within(archiveDialog).getByRole("checkbox", { name: /直接解压到当前目录/ });
      expect(extractCheckbox).toBeChecked();
      await user.click(extractCheckbox);
      await user.click(within(archiveDialog).getByRole("button", { name: "选择压缩包并上传" }));
      await waitFor(() => {
        expect(invokeMock).toHaveBeenCalledWith(
          "hub_pick_and_upload_files",
          expect.objectContaining({
            route: "/api/projects/proj-demo/repositories/repo-orders/files/upload",
            pickMode: "archive",
            extractArchive: false,
          }),
        );
      });

      // 下载当前目录 ZIP（重命名到 src/index.ts 后当前操作目录位于 src）
      await user.click(screen.getByRole("button", { name: "下载当前目录 ZIP" }));
      await waitFor(() => {
        expect(invokeMock).toHaveBeenCalledWith(
          "hub_download_file",
          expect.objectContaining({
            route: "/api/projects/proj-demo/repositories/repo-orders/archive?path=src&format=zip",
          }),
        );
      });
    });

    it("项目尚无仓库时展示友好空态并支持直接上传本地文件夹创建仓库", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const queryMock = vi.fn(async (route: string) => {
        if (route === "/api/projects/proj-demo/repositories") return { items: [] };
        return {};
      });
      invokeMock.mockImplementation(async (cmd: unknown) => {
        if (cmd === "hub_pick_and_upload_files") {
          return {
            cancelled: false,
            status: 201,
            body: {
              uploaded_paths: ["README.md"],
              skipped_paths: [],
              total_bytes: 128,
              commit: "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee",
              source_revision_id: "srev-empty-01",
              source_id: "repo-new-01",
              workspace_revision: null,
            } satisfies FileUploadResult,
          };
        }
        return {};
      });

      const hub = createMockHub({ query: queryMock as Hub["query"] });
      render(
        <HubClock value={hub.now}>
          <ProjectFilesPage hub={hub} nav={nav} />
        </HubClock>,
      );

      expect(await screen.findByText("当前项目还没有代码仓库")).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "上传本地文件夹创建仓库" }));
      await waitFor(() => {
        expect(invokeMock).toHaveBeenCalledWith(
          "hub_pick_and_upload_files",
          expect.objectContaining({
            route: "/api/projects/proj-demo/repositories/import-upload",
            pickMode: "directory",
            extractArchive: false,
          }),
        );
      });
      expect(hub.refresh).toHaveBeenCalled();
    });
  });

  describe("3. 任务工作区文件视图：空闲快捷编辑、仅看改动筛选与 Agent 运行中拦截", () => {
    it("空闲态支持仅看改动筛选、快捷编辑保存（POST .../quick-edit）与刷新工作区版本", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const task = createSampleTask();
      const agent = createSampleAgentSummary("idle", true);
      const onRefreshSummary = vi.fn();

      const wsTree: FileTreeView = {
        root_path: "",
        ref: "rev-4",
        commit: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
        truncated: false,
        entries: [
          { name: "lock.ts", path: "lock.ts", kind: "file", size_bytes: 40, mode: "100644", is_sensitive: false, change_status: "modified" },
          { name: "added.ts", path: "added.ts", kind: "file", size_bytes: 20, mode: "100644", is_sensitive: false, change_status: "added" },
          { name: "removed.ts", path: "removed.ts", kind: "file", size_bytes: 12, mode: "100644", is_sensitive: false, change_status: "deleted" },
          { name: "unchanged.ts", path: "unchanged.ts", kind: "file", size_bytes: 15, mode: "100644", is_sensitive: false, change_status: "unmodified" },
        ],
      };

      const commandMock = vi.fn(async () => ({
        ok: true,
        receipt: {
          command_id: "cmd-qe-01",
          idempotency_key: "idem-qe-01",
          status: 200,
          result: {
            workspace_id: "ws-main-01",
            workspace_revision: 5,
            write_generation: 3,
            changed_paths: ["lock.ts"],
            mode: "quick_edit",
          },
        },
      }));

      const queryMock = vi.fn(async (route: string) => {
        if (route === "/api/workspaces/ws-main-01") return createWorkspaceView(4);
        if (route === "/api/workspaces/ws-main-01/tree") return wsTree;
        if (route === "/api/workspaces/ws-main-01/file?path=lock.ts") {
          return {
            path: "lock.ts",
            size_bytes: 40,
            sha256: "sha256:lock",
            mime_type: "text/typescript",
            preview_kind: "text",
            content_utf8: "export const locked = false;\n",
            truncated: false,
            line_count: 1,
            is_editable: true,
            ref: "rev-4",
            commit: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
            workspace_revision: 4,
            write_generation: 2,
          } satisfies FileContentView;
        }
        throw new Error(`Unexpected query: ${route}`);
      });

      const hub = createMockHub({
        query: queryMock as Hub["query"],
        command: commandMock as Hub["command"],
      });

      render(
        <WorkspaceFilesPane
          hub={hub}
          nav={nav}
          task={task}
          agent={agent}
          workspaceItems={agent.work_items}
          primarySessionState="idle"
          onRefreshSummary={onRefreshSummary}
        />,
      );

      expect(await screen.findByText("工作区当前空闲，可直接编辑或上传文件")).toBeInTheDocument();
      expect(await screen.findByText("unchanged.ts")).toBeInTheDocument();

      // 切换「仅看改动文件」隐藏 unmodified 条目，保留 A/M/D
      await user.click(screen.getByRole("checkbox", { name: "仅看改动文件" }));
      expect(screen.queryByText("unchanged.ts")).not.toBeInTheDocument();
      expect(screen.getByText("lock.ts")).toBeInTheDocument();
      expect(screen.getByText("added.ts")).toBeInTheDocument();
      expect(screen.getByText("removed.ts")).toBeInTheDocument();

      // 快捷编辑保存走 POST /api/workspaces/ws-main-01/quick-edit
      await user.click(screen.getByRole("button", { name: /^lock\.ts/ }));
      await user.click(await screen.findByRole("button", { name: "编辑" }));
      const editor = screen.getByLabelText("编辑文件内容 lock.ts");
      await user.clear(editor);
      await user.type(editor, "export const locked = true;\n");
      await user.click(screen.getByRole("button", { name: "保存" }));

      await waitFor(() => {
        expect(commandMock).toHaveBeenCalledWith(
          "/api/workspaces/ws-main-01/quick-edit",
          expect.objectContaining({
            action: "write",
            path: "lock.ts",
            content_utf8: "export const locked = true;\n",
            expected_workspace_revision: 4,
          }),
          "POST",
          expect.any(Object),
        );
      });
      expect(onRefreshSummary).toHaveBeenCalled();
    });

    it("Agent 运行中时禁用写操作并提供查看 Diff / 人工接管快捷入口，同时仍允许只读预览文件", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const task = createSampleTask();
      const agent = createSampleAgentSummary("running", true);
      const onOpenDiff = vi.fn();
      const onOpenTakeover = vi.fn();

      const queryMock = vi.fn(async (route: string) => {
        if (route === "/api/workspaces/ws-main-01") return createWorkspaceView(4);
        if (route === "/api/workspaces/ws-main-01/tree") {
          return {
            root_path: "",
            ref: "rev-4",
            commit: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
            truncated: false,
            entries: [
              { name: "lock.ts", path: "lock.ts", kind: "file", size_bytes: 28, mode: "100644", is_sensitive: false, change_status: "modified" },
            ],
          } satisfies FileTreeView;
        }
        if (route === "/api/workspaces/ws-main-01/file?path=lock.ts") {
          return {
            path: "lock.ts",
            size_bytes: 28,
            sha256: "sha256:lock",
            mime_type: "text/typescript",
            preview_kind: "text",
            content_utf8: "export const running = true;",
            truncated: false,
            line_count: 1,
            is_editable: true,
            ref: "rev-4",
            commit: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
            workspace_revision: 4,
            write_generation: 2,
          } satisfies FileContentView;
        }
        throw new Error(`Unexpected query: ${route}`);
      });

      const hub = createMockHub({ query: queryMock as Hub["query"] });

      render(
        <WorkspaceFilesPane
          hub={hub}
          nav={nav}
          task={task}
          agent={agent}
          workspaceItems={agent.work_items}
          primarySessionState="running"
          onOpenDiff={onOpenDiff}
          onOpenTakeover={onOpenTakeover}
        />,
      );

      expect(await screen.findByText(/Agent 正在改代码，暂停或等本轮结束后可直接编辑/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "新建文件" })).toBeDisabled();
      expect(screen.getByRole("button", { name: "上传文件" })).toBeDisabled();

      // 仍可随时只读预览文件，但编辑按钮被禁用
      await user.click(await screen.findByRole("button", { name: /^lock\.ts/ }));
      expect(await screen.findByText(/running/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "编辑" })).toBeDisabled();

      await user.click(screen.getByRole("button", { name: "查看 Diff" }));
      expect(onOpenDiff).toHaveBeenCalledWith("wi-main-01");
      await user.click(screen.getByRole("button", { name: "人工接管" }));
      expect(onOpenTakeover).toHaveBeenCalledWith("wi-main-01");
    });

    it("快捷编辑遇到后端返回 409 workspace_agent_running 时优雅切换为 Agent 运行提示", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const task = createSampleTask();
      const agent = createSampleAgentSummary("idle", true);

      const queryMock = vi.fn(async (route: string) => {
        if (route === "/api/workspaces/ws-main-01") return createWorkspaceView(4);
        if (route === "/api/workspaces/ws-main-01/tree") {
          return {
            root_path: "",
            ref: "rev-4",
            commit: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
            truncated: false,
            entries: [
              { name: "lock.ts", path: "lock.ts", kind: "file", size_bytes: 20, mode: "100644", is_sensitive: false, change_status: "modified" },
            ],
          } satisfies FileTreeView;
        }
        if (route === "/api/workspaces/ws-main-01/file?path=lock.ts") {
          return {
            path: "lock.ts",
            size_bytes: 20,
            sha256: "sha256:lock",
            mime_type: "text/typescript",
            preview_kind: "text",
            content_utf8: "export const v = 1;",
            truncated: false,
            line_count: 1,
            is_editable: true,
            ref: "rev-4",
            commit: "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678",
            workspace_revision: 4,
            write_generation: 2,
          } satisfies FileContentView;
        }
        throw new Error(`Unexpected query: ${route}`);
      });

      const commandMock = vi.fn(async () => ({ ok: false, error: "workspace_agent_running" }));
      const hub = createMockHub({
        query: queryMock as Hub["query"],
        command: commandMock as Hub["command"],
      });

      render(
        <WorkspaceFilesPane
          hub={hub}
          nav={nav}
          task={task}
          agent={agent}
          workspaceItems={agent.work_items}
          primarySessionState="idle"
        />,
      );

      await user.click(await screen.findByRole("button", { name: /^lock\.ts/ }));
      await user.click(await screen.findByRole("button", { name: "编辑" }));
      const editor = screen.getByLabelText("编辑文件内容 lock.ts");
      await user.type(editor, "\n// edit");
      await user.click(screen.getByRole("button", { name: "保存" }));

      expect(await screen.findByText(/Agent 正在改代码，暂停或等本轮结束后可直接编辑/)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "新建文件" })).toBeDisabled();
    });

    it("任务对话页顶部支持「对话 / 文件」快速切换，未物化工作区给出提示并可跳至项目仓库文件", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const task = createSampleTask();
      const agent = createSampleAgentSummary("idle", false);

      const queryMock = vi.fn(async (route: string) => {
        if (route === "/api/tasks/task-01") return task;
        if (route === "/api/tasks/task-01/agent-summary") return agent;
        if (route === "/api/projects/proj-demo/model-configs") {
          return {
            schema_revision: "model-config-r2",
            project_id: "proj-demo",
            can_manage_global: true,
            can_manage_project: true,
            secret_store_ready: true,
            project_configs: [],
            global_configs: [],
            effective_default: null,
            official_presets: [],
          } satisfies ModelConfigCatalogView;
        }
        if (route.endsWith("/verifications")) return { items: [] };
        if (route.endsWith("/rework")) return { issues: [] };
        if (route.endsWith("/human-tests")) return [];
        if (route.includes("/deliveries/")) return { delivery_id: "deliv-01" };
        if (route.endsWith("/merge-queue")) {
          return {
            entries: [],
            candidates: [],
            selected_report_id: null,
            selected_build_operation_id: null,
            has_more_entries: false,
            has_more_candidates: false,
          };
        }
        if (route.includes("/timeline")) {
          return {
            session_id: "sess-main-01",
            task_id: "task-01",
            items: [],
            pending_inputs: [],
            next_cursor: null,
            has_more: false,
            prev_cursor: null,
            has_older: false,
            latest_turn_seq: 0,
            stream_cursor: 0,
          } satisfies AgentSessionTimelinePage;
        }
        return {};
      });

      const hub = createMockHub({ query: queryMock as Hub["query"] });

      render(
        <UxModeProvider>
          <HubClock value={hub.now}>
            <ConversationalWorkspace
              hub={hub}
              nav={nav}
              taskId="task-01"
              creatingMode={false}
              createFocusSignal={0}
              inspectorCollapsed
              inspectorIsOverlay={false}
              onTaskCreated={vi.fn()}
              onStartNewTask={vi.fn()}
              onOpenRawDeclaration={vi.fn()}
              onCloseInspectorOverlay={vi.fn()}
            />
          </HubClock>
        </UxModeProvider>,
      );

      const switchBar = await screen.findByRole("tablist", { name: "任务视图切换" });
      await user.click(within(switchBar).getByRole("tab", { name: /文件/ }));
      expect(await screen.findByText("工作区尚未准备完成")).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: "查看项目仓库最新文件" }));
      expect(nav.openFiles).toHaveBeenCalledWith({ sourceId: "repo-orders" });
    });
  });

  describe("4. 本地目录 / ZIP 导入建仓、侧栏「文件」入口与 1 MiB 接管编辑器", () => {
    it("SourceImportSelector 新增「上传本地代码」标签页，支持目录与 ZIP 调用 import-upload 建仓", async () => {
      const user = userEvent.setup();
      const onChangeSourceId = vi.fn();

      const queryMock = vi.fn(async (route: string) => {
        if (route === "/api/projects/proj-demo/repositories") return { items: [] };
        if (route === "/api/projects/proj-demo/git-credentials") return { items: [] };
        return { items: [] };
      });

      invokeMock.mockImplementation(async (cmd: unknown) => {
        if (cmd === "hub_pick_and_upload_files") {
          return {
            cancelled: false,
            status: 201,
            body: {
              uploaded_paths: ["README.md", "src/main.py"],
              skipped_paths: [],
              total_bytes: 512,
              commit: "dddddddddddddddddddddddddddddddddddddddd",
              source_revision_id: "srev-local-01",
              source_id: "repo-local-01",
              workspace_revision: null,
            } satisfies FileUploadResult,
          };
        }
        return {};
      });

      const hub = createMockHub({ query: queryMock as Hub["query"] });

      render(
        <SourceImportSelector
          hub={hub}
          projectId="proj-demo"
          projectRevision={5}
          sourceId=""
          onChangeSourceId={onChangeSourceId}
        />,
      );

      // 展开接入面板并切到「上传本地代码」
      await user.click((await screen.findAllByRole("button", { name: "接入代码仓库" }))[0]);
      await user.click(screen.getByRole("tab", { name: "上传本地代码" }));

      await user.type(screen.getByLabelText("仓库名称（可选）"), "demo-local");
      const branchInput = screen.getByLabelText("默认分支");
      await user.clear(branchInput);
      await user.type(branchInput, "develop");

      await user.click(screen.getByRole("button", { name: "选择本地文件夹并创建仓库" }));
      await waitFor(() => {
        expect(invokeMock).toHaveBeenCalledWith(
          "hub_pick_and_upload_files",
          expect.objectContaining({
            route: "/api/projects/proj-demo/repositories/import-upload",
            pickMode: "directory",
            extractArchive: false,
            displayName: "demo-local",
            defaultBranch: "develop",
            expectedProjectRevision: 5,
          }),
        );
      });
      expect(onChangeSourceId).toHaveBeenCalledWith("srev-local-01");

      // 重新打开测试 ZIP 导入
      await user.click(screen.getAllByRole("button", { name: "接入代码仓库" })[0]);
      await user.click(screen.getByRole("tab", { name: "上传本地代码" }));
      await user.click(screen.getByRole("button", { name: "选择 ZIP 压缩包并创建仓库" }));
      await waitFor(() => {
        expect(invokeMock).toHaveBeenCalledWith(
          "hub_pick_and_upload_files",
          expect.objectContaining({
            route: "/api/projects/proj-demo/repositories/import-upload",
            pickMode: "archive",
            extractArchive: true,
          }),
        );
      });
    });

    it("TaskThreadSidebar 底部导航包含一级入口「文件」并能触发切页", async () => {
      const user = userEvent.setup();
      const onSelectPage = vi.fn();
      const hub = createMockHub();

      render(
        <UxModeProvider>
          <HubClock value={hub.now}>
            <TaskThreadSidebar
              hub={hub}
              page="tasks"
              collapsed={false}
              isOverlay={false}
              connected
              hasProject
              creatingMode={false}
              selectedTaskId=""
              search=""
              isSearching={false}
              activeTasks={[]}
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
              onSelectPage={onSelectPage}
              onOpenConnection={vi.fn()}
              onExpandAndSearch={vi.fn()}
              onCloseOverlay={vi.fn()}
            />
          </HubClock>
        </UxModeProvider>,
      );

      const navEl = screen.getByRole("navigation", { name: "功能模块导航" });
      const filesBtn = within(navEl).getByRole("button", { name: "文件" });
      await user.click(filesBtn);
      expect(onSelectPage).toHaveBeenCalledWith("files");
    });

    it("HumanWorkspaceEditor 前端文本大小上限放宽到 1 MiB（允许保存超过 48 KiB 的文本）", async () => {
      const wsView = createWorkspaceView(4);
      const editorView: WorkspaceEditorView = {
        input_set_ref: makeRef("input_set", "input-01"),
        binding: wsView.workspace.binding,
        manifest_digest: "sha256:manifest-01",
        file: { path: "big.txt", mode: "100644", size_bytes: 10, content_digest: "sha256:abc" },
        content_utf8: "0123456789",
      };

      const hub = createMockHub({
        query: vi.fn(async () => ({ files: [] })) as Hub["query"],
        postRead: vi.fn(async () => editorView) as Hub["postRead"],
      });

      render(
        <HumanWorkspaceEditor
          hub={hub}
          route="/api/workspaces/ws-main-01"
          editor={editorView}
          version={{ expected_version: 5, expected_control_revision: 2, expected_input_validity_revision: 1 }}
          workspace={wsView}
          taskId="task-01"
          workItemId="wi-main-01"
          knownPaths={["big.txt"]}
          onRefresh={vi.fn()}
          onReturn={vi.fn()}
        />,
      );

      const textarea = await screen.findByLabelText("编辑 big.txt");
      expect(screen.getByText(/\/ 1 MiB · Ctrl\+S 保存/)).toBeInTheDocument();

      // 输入 64 KiB 内容（超过旧 48 KiB 上限，但在 1 MiB 之内），保存按钮应保持可用
      fireEvent.change(textarea, { target: { value: "a".repeat(64 * 1024) } });
      expect(screen.getByRole("button", { name: "保存到工作区" })).toBeEnabled();
    });
  });
});
