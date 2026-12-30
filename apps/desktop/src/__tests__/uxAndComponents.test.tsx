import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { DeliveryProgress } from "../components/DeliveryProgress";
import {
  DeploymentResourceFields,
  resolveDefaultResources,
} from "../components/DeploymentResourceFields";
import { EnvironmentProbes } from "../components/env-probes/EnvironmentProbes";
import { HumanTestConclusionForm } from "../components/HumanTestConclusionForm";
import { IncidentCloseModal } from "../components/incident-detail/IncidentCloseModal";
import { IncidentDetailPane } from "../components/incident-detail/IncidentDetailPane";
import { ReceiptToast } from "../components/ReceiptCenter";
import { ShellHeader } from "../components/ShellHeader";
import { InboxPanel } from "../InboxPanel";
import type { AppNavigation } from "../lib/navigation";
import { describeRouteResult } from "../lib/routeLabels";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import { UxModeProvider } from "../lib/uxMode";
import {
  DARK_MEDIA_QUERY,
  readThemePreference,
  resolveTheme,
  saveThemePreference,
  syncWindowTheme,
  THEME_STORAGE_KEY,
} from "../lib/windowTheme";
import { ModelConfigPanel } from "../ModelConfigPanel";
import { ProjectMembersPanel } from "../ProjectMembersPanel";
import type {
  DeliveryProgress as DeliveryProgressData,
  EngineeringRef,
  HumanTestSession,
  IncidentDetailView,
  IncidentView,
  ModelConfigCatalogView,
  ModelConfigTestResult,
  NotificationOverviewView,
  ProbeOverviewView,
  ProbeTrial,
  Project,
  ProjectInbox,
  ProjectOverview,
  ResourceVector,
  RoleBindingPage,
} from "../types";
import type { CommandFeedback, Hub } from "../useHub";

const invokeMock = vi.fn();

vi.mock("@tauri-apps/api/core", () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
}));

const MIB = 1024 * 1024;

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

function createSampleProject(): Project {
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
      default_human_test: "required",
      default_human_test_skip_allowed: false,
    },
  };
}

function createSampleOverview(project: Project = createSampleProject()): ProjectOverview {
  return {
    schema_revision: "overview-r1",
    stream_id: "stream-demo",
    cursor: 24,
    permission_revision: 3,
    captured_at: "2026-12-28T02:00:00Z",
    project,
    available_actions: [
      "resource.read",
      "project.manage",
      "task.command",
      "human_test.enter",
      "human_test.pass",
      "human_test.request_changes",
      "human_test.skip",
      "deployment.approve",
      "incident.respond",
      "incident.request",
      "incident.approve",
      "maintenance.request",
      "maintenance.approve",
    ],
    counts: {
      tasks_total: 3,
      tasks_active: 1,
      environments_total: 1,
      releases_total: 1,
      plans_total: 1,
      plans_pending_approval: 1,
      incidents_open: 0,
      config_todos_open: 0,
      human_tests_pending: 0,
    },
    environments: [
      {
        binding_id: "bind-prod",
        environment_id: "prod",
        target_id: "target-main",
        revision: 2,
        digest: "sha256:envprod",
        live_release_id: "rel-01",
        active_operation_id: null,
        active_delivery_id: null,
        confirmed_delivery_id: "deliv-01",
        version_status: "confirmed",
        observation_status: "current",
      },
    ],
  };
}

function createMockHub(overrides: Partial<Hub> = {}): Hub {
  const project = createSampleProject();
  const overview = createSampleOverview(project);
  const availableActions = overrides.availableActions ?? overview.available_actions;
  const writable = overrides.writable ?? true;
  const connectedLive = overrides.connectedLive ?? true;

  return {
    identity: {
      schema_revision: "identity-r1",
      user_id: "user-linqing",
      username: "linqing",
      display_name: "林清",
      session_id: "sess-01",
      expires_at: "2026-12-28T10:00:00Z",
      access_expires_at: "2026-12-28T02:30:00Z",
    },
    savedAccounts: [],
    currentHubUrl: "https://hub.example.com",
    currentAccountId: "acct-linqing",
    autoLoggingInAccount: null,
    projects: [project],
    projectsNextCursor: null,
    loadingMoreProjects: false,
    loadMoreProjects: vi.fn(async () => {}),
    reloadProjects: vi.fn(async () => {}),
    selectedProjectId: project.project_id,
    overview,
    project,
    environments: overview.environments,
    counts: overview.counts,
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
    now: () => Date.parse("2026-12-28T02:00:00Z"),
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
      password_updated_at: "2026-12-28T02:00:00Z",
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

function makeRef(kind: EngineeringRef["kind"], objectId: string): EngineeringRef {
  return {
    kind,
    object_id: objectId,
    revision: "1",
    authority: "hub",
    digest: "sha256:abcdef01",
    digest_algorithm: "sha256",
  };
}

function createSampleHumanTestSession(skipAllowed: boolean): HumanTestSession {
  const inputRef = makeRef("input_set", "input-01");
  return {
    schema_revision: "human-test-r1",
    session_id: "ht-sess-01",
    command_id: "cmd-ht-01",
    project_id: "proj-demo",
    task_id: "task-demo-01",
    round_id: "round-01",
    revision: 2,
    task_version: 4,
    control_revision: 1,
    input_validity_revision: 1,
    candidate_id: "cand-01",
    candidate_ref: makeRef("candidate", "cand-01"),
    verification_report_id: "rep-01",
    verification_report_ref: makeRef("evidence", "rep-01"),
    build_operation_id: "op-build-01",
    build_evidence_ref: makeRef("build", "op-build-01"),
    verification_mode: "live_preview",
    passed_check_ids: ["check-http"],
    source_input_set_ref: inputRef,
    final_input_set_ref: inputRef,
    input_set: {
      protocol_revision: "decisions-r1",
      input_set_id: "input-01",
      canonicalization: "rfc8785-reference-set-r1",
      references: [inputRef],
      set_digest: "sha256:input01",
    },
    artifact_refs: [],
    requirement_ref: makeRef("requirement", "req-01"),
    acceptance_assets_ref: makeRef("acceptance_assets", "acc-01"),
    policy_ref: makeRef("policy", "pol-01"),
    policy: {
      record_kind: "human_policy",
      is_completion_gate: true,
      skip_allowed: skipAllowed,
    },
    test_config_ref: makeRef("environment_config", "cfg-01"),
    dataset_ref: makeRef("parameter_set", "data-01"),
    tester: { kind: "human", subject_id: "user-linqing", delegator_id: null },
    tester_display_name: "林清",
    environment_id: "preview-env-01",
    environment_ref: makeRef("environment", "preview-env-01"),
    state: "testing",
    preparation_reason: null,
    wait_condition_id: "wait-01",
    entry_authorization_decision_id: "auth-01",
    access_authorization_decision_id: "auth-02",
    created_at: "2026-12-28T01:30:00Z",
    ready_at: "2026-12-28T01:31:00Z",
    expires_at: "2026-12-28T03:00:00Z",
    last_human_activity_at: "2026-12-28T01:45:00Z",
    idle_warning_at: null,
    renewed_at: null,
    ended_at: null,
    feedback: null,
    conclusion: null,
    concluded_by_display_name: null,
    conclusion_ref: null,
  };
}

function createSampleIncident(overrides: Partial<IncidentView> = {}): IncidentView {
  return {
    incident_id: "inc-prod-01",
    project_id: "proj-demo",
    binding_id: "bind-prod",
    environment_id: "prod",
    delivery_id: "deliv-01",
    group_key: "grp-api-health",
    source: "internal_http",
    reason: "http_status",
    severity: "critical",
    impact: "订单接口返回 503，无法创建订单",
    policy_id: "pol-probe-01",
    command_id: null,
    affected_services: ["api"],
    status: "resolved",
    opened_at: "2026-12-28T01:00:00Z",
    updated_at: "2026-12-28T01:30:00Z",
    first_failed_at: "2026-12-28T01:00:00Z",
    last_observed_at: "2026-12-28T01:30:00Z",
    trigger_sample: null,
    live_source: null,
    owner_id: "user-linqing",
    owner_display_name: "林清",
    acknowledged_at: "2026-12-28T01:05:00Z",
    acknowledged_by: "user-linqing",
    acknowledged_by_display_name: "林清",
    has_business_probes: true,
    required_probe_keys: ["api-health"],
    previous_id: null,
    revision: 3,
    resolved_at: "2026-12-28T01:28:00Z",
    closed_at: null,
    drift_id: null,
    confirmed_plan_id: "plan-prod-01",
    confirmed_operation_id: "op-dep-01",
    confirmed_release_id: "rel-01",
    confirmed_services: ["api"],
    ...overrides,
  };
}

function createSampleIncidentDetail(
  incidentOverrides: Partial<IncidentView> = {},
  detailOverrides: Partial<IncidentDetailView> = {},
): IncidentDetailView {
  const incident = createSampleIncident(incidentOverrides);
  return {
    incident,
    delivery_id: incident.delivery_id,
    repair_delivery_ids: [],
    services: ["api"],
    probes: [],
    policy: null,
    samples: [],
    drift: null,
    recovery: [],
    notifications: [],
    deployment_id: "op-dep-01",
    active_operation_id: null,
    confirmed_plan_id: "plan-prod-01",
    confirmed_operation_id: "op-dep-01",
    confirmed_release_id: "rel-01",
    confirmed_services: ["api"],
    incident_live_source: null,
    current_runtime: null,
    has_business_probes: true,
    recovery_note: "健康探针连续 3 次通过恢复窗口，接口响应正常。",
    responses: [],
    remediation: null,
    ...detailOverrides,
  };
}

describe("核心表单校验、双层交互模式与实测防回归", () => {
  beforeEach(() => {
    localStorage.clear();
    invokeMock.mockReset();
  });

  afterEach(() => {
    localStorage.clear();
  });

  it("双层交互模式默认处于日常视图，点击切换至专家运维并持久化到 localStorage", async () => {
    const user = userEvent.setup();
    const hub = createMockHub();
    const renderHeader = () =>
      render(
        <UxModeProvider>
          <ShellHeader
            hub={hub}
            themePreference="light"
            onCycleTheme={vi.fn()}
            onOpenPalette={vi.fn()}
            onOpenConnection={vi.fn()}
            onCreateProject={vi.fn()}
          />
        </UxModeProvider>,
      );

    const first = renderHeader();
    const standardBtn = screen.getByRole("button", { name: "日常视图" });
    const expertBtn = screen.getByRole("button", { name: "专家运维" });

    expect(standardBtn).toHaveAttribute("aria-pressed", "true");
    expect(expertBtn).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByText("快速搜索任务、环境或页面…")).toBeInTheDocument();

    // 切换至专家运维模式并持久化
    await user.click(expertBtn);
    expect(expertBtn).toHaveAttribute("aria-pressed", "true");
    expect(standardBtn).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByText("搜索页面、任务、版本或操作 ID…")).toBeInTheDocument();
    expect(localStorage.getItem("cloudhelm-ux-mode")).toBe("expert");

    // 重新挂载后自动恢复已持久化的专家运维模式
    first.unmount();
    renderHeader();
    expect(screen.getByRole("button", { name: "专家运维" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByText("搜索页面、任务、版本或操作 ID…")).toBeInTheDocument();

    // 切回日常视图
    await user.click(screen.getByRole("button", { name: "日常视图" }));
    expect(localStorage.getItem("cloudhelm-ux-mode")).toBe("standard");
  });

  it("交付进度视图在日常模式下突出主干交付阶段与主行动按钮，底层编号默认收起并在专家模式展开", async () => {
    const user = userEvent.setup();
    const nav = createNav();
    const hub = createMockHub();

    const delivery: DeliveryProgressData = {
      project_id: "proj-demo",
      delivery_id: "deliv-main-01",
      origin: "requirement",
      source_id: "task-demo-01",
      source_revision_id: "rev-01",
      source_commit: "abcdef1234567890",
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
      task_id: "task-demo-01",
      task_state: "completed",
      completion_report_id: "comp-01",
      merge_entry_id: "mq-01",
      merge_state: "merged",
      build_operation_id: "op-build-01",
      build_step: null,
      configuration: null,
      final_check: null,
      release_check: null,
      release_id: "rel-01",
      release_valid: true,
      release_invalid_reasons: [],
      deployments: [
        {
          binding_id: "bind-prod",
          environment_id: "prod",
          todo_id: null,
          plan_id: "plan-prod-01",
          operation_id: "op-dep-01",
          state: "approval_pending",
          last_completed_at: null,
          reason_code: "deployment_manual_approval_required",
          resume_by: "批准部署计划后自动上线",
          monitoring_status: "disabled",
          monitoring_reason: null,
          required_probes: 0,
          passed_probes: 0,
        },
      ],
      related: [],
      actions: [
        {
          action: "approve_plan",
          label: "去批准上线",
          target_id: "plan-prod-01",
          binding_id: "bind-prod",
          release_id: "rel-01",
          allowed: true,
          reason_code: null,
        },
      ],
      last_completed: {
        kind: "release",
        object_id: "rel-01",
        state: "completed",
        action: null,
        reason_code: null,
        resume_by: null,
      },
      current: {
        kind: "deployment_plan",
        object_id: "plan-prod-01",
        state: "approval_pending",
        action: "approve_plan",
        reason_code: "deployment_manual_approval_required",
        resume_by: "批准部署计划后自动上线",
      },
      final_result: null,
    };

    const standardView = render(
      <UxModeProvider>
        <DeliveryProgress hub={hub} delivery={delivery} nav={nav} />
      </UxModeProvider>,
    );

    // 主干五阶段全部清晰呈现
    expect(screen.getByText("1. 需求开发")).toBeInTheDocument();
    expect(screen.getByText("2. 验收合入")).toBeInTheDocument();
    expect(screen.getByText("3. 预览人测")).toBeInTheDocument();
    expect(screen.getByText("4. 准备上线")).toBeInTheDocument();
    expect(screen.getByText("5. 运行监测")).toBeInTheDocument();

    // 主行动按钮直接可点击并跳转到部署计划
    await user.click(screen.getByRole("button", { name: "去批准上线" }));
    expect(nav.openPlan).toHaveBeenCalledWith("plan-prod-01");

    // 底层明细在日常模式下默认折叠，且折叠块之外不直接显示「交付 ID」和「查看原操作」入口
    const expertDetails = standardView.container.querySelector("details.ch-expert-section");
    expect(expertDetails).not.toBeNull();
    expect(expertDetails).not.toHaveAttribute("open");
    const outerInspectButtons = screen
      .queryAllByRole("button", { name: "查看原操作" })
      .filter(btn => !expertDetails?.contains(btn));
    expect(outerInspectButtons).toHaveLength(0);
    const outerDeliveryIdChips = Array.from(
      standardView.container.querySelectorAll(".ch-id-chip-label"),
    ).filter(el => el.textContent === "交付 ID" && !expertDetails?.contains(el));
    expect(outerDeliveryIdChips).toHaveLength(0);

    // 切换到专家模式渲染工作台待办面板（InboxPanel），验证专家折叠块自动展开
    standardView.unmount();
    localStorage.setItem("cloudhelm-ux-mode", "expert");

    const sampleInbox: ProjectInbox = {
      schema_revision: "inbox-r1",
      project_id: "proj-demo",
      captured_at: "2026-12-28T02:00:00Z",
      action_required_count: 1,
      truncated: false,
      truncated_sections: {
        tasks: false,
        pending_approvals: false,
        config_needed: false,
        incident_actions: false,
        human_tests: false,
      },
      running_pipelines: [],
      pending_approvals: [
        {
          plan_id: "plan-prod-01",
          plan_digest: "sha256:plan01",
          binding_id: "bind-prod",
          environment_id: "prod",
          target_id: "target-main",
          release_id: "rel-01",
          current_release_id: null,
          delivery_id: "deliv-main-01",
          source_revision_id: "rev-01",
          task_id: "task-demo-01",
          task_title: "支持批量导出账单",
          task_goal_summary: "新增账单导出能力",
          change_summary: "新增导出接口与页面入口",
          change_highlights: [],
          changed_paths: [],
          source_commit: "abcdef123456",
          services: ["api"],
          has_database_migration: false,
          from_database_revision: null,
          target_database_revision: null,
          start_before: "2026-12-28T04:00:00Z",
          created_at: "2026-12-28T01:55:00Z",
          readiness: null,
          readiness_ready: true,
          can_approve: true,
        },
      ],
      config_needed: [],
      incident_actions: [],
      task_attentions: [],
      human_tests: [],
    };
    const inboxHub = createMockHub({
      inbox: sampleInbox,
      query: vi.fn(async (route: string) => {
        if (route.endsWith("/model-configs")) {
          return {
            schema_revision: "model-config-r2",
            project_id: "proj-demo",
            can_manage_global: true,
            can_manage_project: true,
            secret_store_ready: true,
            project_configs: [],
            global_configs: [],
            effective_default: {
              scope_kind: "global",
              project_id: null,
              config_id: "cfg-default",
              revision: 1,
              model_name: "gpt-5.4",
              reason: "global_explicit_default",
            },
            official_presets: [],
          };
        }
        return {
          items: [
            {
              repository_id: "repo-01",
              project_id: "proj-demo",
              target_branch: "refs/heads/main",
              latest_commit: "abcdef123456",
            },
          ],
        };
      }) as Hub["query"],
    });

    const expertInbox = render(
      <UxModeProvider>
        <InboxPanel hub={inboxHub} nav={nav} onCreateTask={vi.fn()} />
      </UxModeProvider>,
    );

    expect(await screen.findByText("专家运维视图")).toBeInTheDocument();
    const inboxDetails = expertInbox.container.querySelector("details.ch-expert-section");
    expect(inboxDetails).not.toBeNull();
    expect(inboxDetails).toHaveAttribute("open");
  });

  it("路由结果文案无重字、HTTP 200 不错报后台执行，且 Toast 随 seq 切换即时更新", () => {
    // 校验常见核心路由文案准确性
    const humanTestDone = describeRouteResult("/api/tasks/task-1/human-tests/ht-1/conclusion", 200);
    const heartbeatDone = describeRouteResult("/api/tasks/task-1/human-tests/ht-1/activity", 200);
    const approveSync = describeRouteResult("/api/projects/proj-demo/deployment-plans/plan-1/approvals", 200);
    const approveAsync = describeRouteResult("/api/projects/proj-demo/deployment-plans/plan-1/approvals", 202);
    const buildAsync = describeRouteResult("/api/projects/proj-demo/builds", 202);
    const buildSync = describeRouteResult("/api/projects/proj-demo/builds", 200);

    expect(humanTestDone).toBe("人工测试结论已提交");
    expect(humanTestDone).not.toContain("已提交提交");
    expect(heartbeatDone).toBe("已标记仍在核验");
    expect(approveSync).toBe("部署计划已批准");
    expect(approveAsync).toBe("部署执行已启动");
    expect(buildAsync).toBe("镜像构建已受理");
    expect(buildSync).toBe("镜像构建已完成");

    const nav = createNav();
    const onDismiss = vi.fn();
    const onOpenDrawer = vi.fn();

    const firstFeedback: CommandFeedback = {
      seq: 1,
      method: "POST",
      route: "/api/tasks/task-1/human-tests/ht-1/conclusion",
      receipt: {
        command_id: "cmd-01",
        idempotency_key: "idem-01",
        status: 200,
        result: { status: "completed" },
      },
    };

    const { rerender } = render(
      <ReceiptToast
        feedback={firstFeedback}
        open
        onDismiss={onDismiss}
        onOpenDrawer={onOpenDrawer}
        nav={nav}
      />,
    );

    expect(screen.getByText("人工测试结论已提交")).toBeInTheDocument();
    expect(screen.getByText("已生效，页面状态已更新。")).toBeInTheDocument();
    expect(screen.queryByText(/后台正在执行|后台已受理/)).not.toBeInTheDocument();

    // seq 切换为 HTTP 202 的异步发起镜像构建
    const secondFeedback: CommandFeedback = {
      seq: 2,
      method: "POST",
      route: "/api/projects/proj-demo/builds",
      receipt: {
        command_id: "cmd-02",
        idempotency_key: "idem-02",
        status: 202,
        result: { operation_id: "op-build-88" },
      },
    };

    rerender(
      <ReceiptToast
        feedback={secondFeedback}
        open
        onDismiss={onDismiss}
        onOpenDrawer={onOpenDrawer}
        nav={nav}
      />,
    );

    expect(screen.getByText("镜像构建已受理")).toBeInTheDocument();
    expect(screen.queryByText("人工测试结论已提交")).not.toBeInTheDocument();
    expect(screen.getByText("后台已受理，正在推进，结果会自动同步。")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "核对进度" })).toBeInTheDocument();

    // seq 再次切换回 HTTP 200 同步配置保存，旧标题与旧操作按钮不得残留
    const thirdFeedback: CommandFeedback = {
      seq: 3,
      method: "POST",
      route: "/api/projects/proj-demo/environments/bind-prod/configurations",
      receipt: {
        command_id: "cmd-03",
        idempotency_key: "idem-03",
        status: 200,
        result: { revision: 2 },
      },
    };

    rerender(
      <ReceiptToast
        feedback={thirdFeedback}
        open
        onDismiss={onDismiss}
        onOpenDrawer={onOpenDrawer}
        nav={nav}
      />,
    );

    expect(screen.getByText("环境运行配置已保存")).toBeInTheDocument();
    expect(screen.queryByText("镜像构建已受理")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "核对进度" })).not.toBeInTheDocument();
  });

  it("模型配置卡片直接提供测试连通性入口，点击后调用测通接口并就地展示耗时与 HTTP 200", async () => {
    const user = userEvent.setup();
    const catalog: ModelConfigCatalogView = {
      schema_revision: "model-config-r2",
      project_id: "proj-demo",
      can_manage_global: true,
      can_manage_project: true,
      secret_store_ready: true,
      project_configs: [
        {
          config_id: "cfg-main",
          revision: 2,
          scope_kind: "project",
          project_id: "proj-demo",
          display_name: "主力研发模型",
          api_protocol: "openai_responses",
          base_url: "https://api.example.com/v1",
          auth_mode: "secret_store",
          has_secret: true,
          secret_version_id: "sec-ver-01",
          key_hint: "sk-***90ab",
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
                short: {
                  input_rate: "2.5",
                  output_rate: "10",
                  cached_input_rate: "0.5",
                  cache_write_rate: null,
                },
                long_context_threshold_tokens: null,
                long: null,
                missing_cache_policy: "strict",
                service_tier_multipliers: {},
              },
            },
          ],
          default_model_name: "gpt-5.4",
          price_revision: "price-r1",
          enabled: true,
          is_scope_default: true,
          is_effective_default: true,
          created_at: "2026-12-28T01:00:00Z",
        },
      ],
      global_configs: [],
      effective_default: {
        scope_kind: "project",
        project_id: "proj-demo",
        config_id: "cfg-main",
        revision: 2,
        model_name: "gpt-5.4",
        reason: "project_explicit_default",
      },
      official_presets: [],
    };

    const testReply: ModelConfigTestResult = {
      ok: true,
      code: "ok",
      http_status: 200,
      latency_ms: 146,
      api_protocol: "openai_responses",
      model_found: true,
      discovered_model_count: 14,
      resolved_model: "gpt-5.4",
      observed_service_tier: null,
      message: "模型接口连接与鉴权校验通过",
    };

    const submitSecret = vi.fn(async () => testReply);
    const hub = createMockHub({
      query: vi.fn(async () => catalog) as Hub["query"],
      submitSecret: submitSecret as Hub["submitSecret"],
    });

    render(
      <UxModeProvider>
        <ModelConfigPanel hub={hub} />
      </UxModeProvider>,
    );

    expect(await screen.findByText("主力研发模型")).toBeInTheDocument();
    const testBtn = screen.getByRole("button", { name: "测试连通性" });
    expect(testBtn).toBeEnabled();

    await user.click(testBtn);

    expect(submitSecret).toHaveBeenCalledTimes(1);
    expect(submitSecret).toHaveBeenCalledWith(
      "/api/projects/proj-demo/model-configs/test",
      expect.objectContaining({
        config_id: "cfg-main",
        secret_version_id: "sec-ver-01",
        model_name: "gpt-5.4",
        base_url: "https://api.example.com/v1",
        verify_inference: false,
      }),
    );

    expect(await screen.findByText(/连通成功 · 146ms · HTTP 200/)).toBeInTheDocument();
    expect(screen.getByText("模型接口连接与鉴权校验通过")).toBeInTheDocument();
    expect(screen.getByText("发现 14 个模型")).toBeInTheDocument();
    expect(screen.getByText("目标模型可用")).toBeInTheDocument();
  });

  it("项目成员按人聚合，同一用户拥有 3 个角色绑定时合并渲染为 1 张成员卡片并展示 3 个角色徽章", async () => {
    const page: RoleBindingPage = {
      next_cursor: null,
      items: [
        {
          binding_id: "rb-01",
          project_id: "proj-demo",
          user_id: "user-linqing",
          display_name: "林清",
          role: "developer",
          actions: ["resource.read", "task.command", "workspace.write"],
          revision: 1,
          revoked: false,
        },
        {
          binding_id: "rb-02",
          project_id: "proj-demo",
          user_id: "user-linqing",
          display_name: "林清",
          role: "reviewer",
          actions: ["resource.read", "review.submit"],
          revision: 1,
          revoked: false,
        },
        {
          binding_id: "rb-03",
          project_id: "proj-demo",
          user_id: "user-linqing",
          display_name: "林清",
          role: "tester",
          actions: ["human_test.enter", "human_test.pass"],
          revision: 1,
          revoked: false,
        },
      ],
    };

    const hub = createMockHub({
      query: vi.fn(async () => page) as Hub["query"],
    });

    const { container } = render(
      <UxModeProvider>
        <ProjectMembersPanel hub={hub} />
      </UxModeProvider>,
    );

    expect(await screen.findByText("项目成员 (1 人 · 3 条角色绑定)")).toBeInTheDocument();

    const cards = container.querySelectorAll(".ch-member-card");
    expect(cards).toHaveLength(1);

    const card = within(cards[0] as HTMLElement);
    expect(card.getByText("林清")).toBeInTheDocument();
    expect(card.getByText("持有 3 个角色")).toBeInTheDocument();
    expect(card.getByText("开发")).toBeInTheDocument();
    expect(card.getByText("审查者")).toBeInTheDocument();
    expect(card.getByText("测试者")).toBeInTheDocument();
    expect(
      card.getByRole("button", { name: "撤销 林清 (user-linqing) 的开发角色" }),
    ).toBeInTheDocument();
    expect(
      card.getByRole("button", { name: "撤销 林清 (user-linqing) 的审查者角色" }),
    ).toBeInTheDocument();
    expect(
      card.getByRole("button", { name: "撤销 林清 (user-linqing) 的测试者角色" }),
    ).toBeInTheDocument();
  });

  it("健康探针点击试跑一次后表单保持展开不折叠，展示试跑结果并明确提示尚未保存启用巡检", async () => {
    const user = userEvent.setup();
    const route = "/api/projects/proj-demo/environments/bind-prod/probes";
    const notificationRoute = "/api/projects/proj-demo/environments/bind-prod/notification-policy";

    const probeOverview: ProbeOverviewView = {
      can_manage: true,
      entries: [],
      drift: null,
    };
    const notificationOverview: NotificationOverviewView = {
      policy: null,
      channels: [],
      channels_configured: false,
      can_manage: true,
    };
    const trialResponse: ProbeTrial = {
      command_id: "cmd-trial-01",
      trial_id: "trial-01",
      probe_key: "api-health",
      settings: {
        probe_key: "api-health",
        source: "internal_http",
        kind: "http",
        service: "api",
        port: 8080,
        path: "/health",
        method: "GET",
        headers: {},
        expected_statuses: [200],
        body_contains: null,
        json_assertions: null,
        external_url: null,
        interval_seconds: 60,
        timeout_seconds: 5,
        failure_threshold: 3,
        recovery_seconds: 60,
        enabled: true,
      },
      created_at: "2026-12-28T02:00:00Z",
      result: {
        status_code: 200,
        duration_ms: 42,
        passed: true,
        reason: "ok",
      },
      expired: false,
    };

    invokeMock.mockImplementation(async (cmd: string, args?: Record<string, unknown>) => {
      if (cmd === "hub_request") {
        const req = args?.request as { route?: string; idempotency_key?: string } | undefined;
        return {
          receipt: {
            command_id: "cmd-trial-01",
            idempotency_key: req?.idempotency_key ?? "idem-trial",
            status: 200,
            result: trialResponse,
          },
        };
      }
      if (cmd === "hub_ack") return "ok";
      throw new Error(`未预期原生命令: ${cmd}`);
    });

    const commandMock = vi.fn(async () => ({ ok: true }));
    const hub = createMockHub({
      command: commandMock,
      query: vi.fn(async (reqRoute: string) => {
        if (reqRoute === route) return probeOverview;
        if (reqRoute === notificationRoute) return notificationOverview;
        throw new Error(`未预期查询路由: ${reqRoute}`);
      }) as Hub["query"],
    });

    render(
      <UxModeProvider>
        <EnvironmentProbes
          hub={hub}
          route={route}
          bindingId="bind-prod"
          reload={0}
          services={["api", "web"]}
        />
      </UxModeProvider>,
    );

    const openCreateBtn = await screen.findByRole("button", { name: "新增探针" });
    await user.click(openCreateBtn);

    const probeKeyInput = screen.getByLabelText("探针标识（probe_key）");
    await user.type(probeKeyInput, "api-health");
    await user.click(screen.getByRole("button", { name: "试跑一次" }));

    // 校验试跑接口被调用且未触发真正保存命令
    await waitFor(() => {
      expect(invokeMock).toHaveBeenCalledWith(
        "hub_request",
        expect.objectContaining({
          generation: "gen-main",
          request: expect.objectContaining({
            method: "POST",
            route: `${route}/trials`,
          }),
        }),
      );
    });
    expect(commandMock).not.toHaveBeenCalled();

    // 表单必须保持展开状态，不能自动收起
    expect(screen.getByLabelText("探针标识（probe_key）")).toHaveValue("api-health");
    expect(screen.getByRole("button", { name: "保存并启用巡检" })).toBeInTheDocument();

    // 展示试跑结果与未保存防误导警告
    expect(await screen.findByText("试跑通过 · HTTP 200 · 42ms")).toBeInTheDocument();
    expect(screen.getByText("当前探针配置尚未保存")).toBeInTheDocument();
    expect(
      screen.getByText(
        "试跑仅用于验证配置，当前探针尚未保存，点击下方「保存并启用巡检」才会开始定期监测。",
      ),
    ).toBeInTheDocument();
  });

  it("故障关闭二次确认弹窗校验恢复状态，填写关闭说明并确认后提交 { action: 'close', note }", async () => {
    const user = userEvent.setup();

    // 先验证未满足持续恢复条件时禁用确认关闭按钮
    const blockedDetail = createSampleIncidentDetail(
      { status: "investigating", resolved_at: null },
      { recovery: ["探针 api-health 尚未连续通过恢复窗口"] },
    );
    const blockedConfirm = vi.fn();
    const blockedRender = render(
      <IncidentCloseModal
        open
        data={blockedDetail}
        closing={false}
        error=""
        onConfirm={blockedConfirm}
        onClose={vi.fn()}
      />,
    );

    expect(screen.getByText("尚未满足关闭条件")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "确认关闭故障" })).toBeDisabled();
    blockedRender.unmount();

    // 再验证完整故障详情页点击「关闭故障」弹出二次确认并提交 { action: "close", note }
    const route = "/api/projects/proj-demo/incidents/inc-prod-01";
    const resolvedDetail = createSampleIncidentDetail();
    const commandMock = vi.fn(async () => ({ ok: true }));
    const nav = createNav();
    const hub = createMockHub({
      command: commandMock,
      query: vi.fn(async (reqRoute: string) => {
        if (reqRoute === route) return resolvedDetail;
        if (reqRoute === `${route}/repair-progress`) return { items: [], repair_task_id: null };
        if (reqRoute === `${route}/investigation`) {
          return {
            incident_id: "inc-prod-01",
            report: {
              generated_at: "2026-12-28T01:28:00Z",
              release_id: "rel-01",
              evidence: ["探针连续恢复"],
              inferences: [],
              unknowns: [],
              suggestions: [],
              recommendation: "inspect",
            },
            can_start: false,
            budget: null,
            run: null,
            run_id: null,
            run_state: null,
            reason_code: null,
            agent_summary: null,
            agent_requested_action: null,
            latest_response_id: null,
            items: [],
          };
        }
        if (reqRoute === `${route}/repairs`) return { items: [] };
        if (reqRoute.includes("/restarts")) return { items: [], can_request: true, can_approve: true };
        if (reqRoute.includes("/notification-channels")) return { items: [] };
        if (reqRoute.endsWith("/environments/bind-prod")) {
          return {
            environment_revision: 2,
            runtime: { services: {}, can_mutate_from_live_source: true },
          };
        }
        return {};
      }) as Hub["query"],
    });

    render(
      <UxModeProvider>
        <IncidentDetailPane
          hub={hub}
          nav={nav}
          list={{
            items: [resolvedDetail.incident],
            can_respond: true,
            can_request: true,
            can_approve: true,
          }}
          onSelect={vi.fn()}
          onRefresh={vi.fn()}
          route={route}
          reload={0}
        />
      </UxModeProvider>,
    );

    const openCloseBtn = await screen.findByRole("button", { name: "关闭故障" });
    await user.click(openCloseBtn);

    const dialog = await screen.findByRole("dialog", { name: "确认关闭「prod」故障？" });
    expect(within(dialog).getByText("已满足持续恢复条件")).toBeInTheDocument();
    expect(
      within(dialog).getByText("健康探针连续 3 次通过恢复窗口，接口响应正常。"),
    ).toBeInTheDocument();

    const noteInput = within(dialog).getByLabelText("关闭说明 / 复盘备注（可选）");
    await user.type(noteInput, "已完成故障复盘并确认订单接口连续健康");
    await user.click(within(dialog).getByRole("button", { name: "确认关闭故障" }));

    expect(commandMock).toHaveBeenCalledTimes(1);
    expect(commandMock).toHaveBeenCalledWith(
      `${route}/actions`,
      {
        action: "close",
        note: "已完成故障复盘并确认订单接口连续健康",
      },
      "POST",
      expect.objectContaining({
        lockKey: "incident:inc-prod-01:close",
      }),
    );
  });

  it("单安装节点配额默认对齐节点硬上限，输入低于硬上限的磁盘或内存值时即时给出超下限告警", async () => {
    const user = userEvent.setup();
    const minQuota: ResourceVector = {
      cpu_millicores: 2000,
      memory_mib: 2048,
      disk_bytes: 10240 * MIB,
      pids: 256,
      heavy_slots: 0,
      preview_slots: 0,
    };
    const capacity: ResourceVector = {
      cpu_millicores: 4000,
      memory_mib: 8192,
      disk_bytes: 40960 * MIB,
      pids: 1024,
      heavy_slots: 1,
      preview_slots: 1,
    };

    // 验证默认配额解析自动对齐推荐/硬上限
    const resolved = resolveDefaultResources({
      draft: null,
      saved: null,
      recommended: minQuota,
      minimum: minQuota,
    });
    expect(resolved.usingRecommended).toBe(true);
    expect(resolved.value).toEqual(minQuota);

    function ResourceFormHarness() {
      const [quota, setQuota] = useState<ResourceVector | null>(resolved.value);
      return (
        <DeploymentResourceFields
          value={quota}
          onChange={setQuota}
          availableCapacity={capacity}
          recommendedResources={minQuota}
          minimumResources={minQuota}
          isUsingRecommendedDefault={resolved.usingRecommended}
        />
      );
    }

    const { container } = render(<ResourceFormHarness />);

    expect(screen.getByText("已按节点推荐配额预填")).toBeInTheDocument();
    expect(screen.getByText(/当前节点为单安装专用节点，固定硬上限为/)).toBeInTheDocument();
    expect(
      screen.queryByText(/当前填写的资源配额低于单安装节点的固定硬上限/),
    ).not.toBeInTheDocument();

    // 将内存和磁盘改低到硬上限以下，验证即时告警
    const memoryInput = screen.getByLabelText(/内存（MiB）/);
    const diskInput = screen.getByLabelText(/磁盘（MiB）/);
    await user.clear(memoryInput);
    await user.type(memoryInput, "512");
    await user.clear(diskInput);
    await user.type(diskInput, "2048");

    expect(
      screen.getByText(/当前填写的资源配额低于单安装节点的固定硬上限，提交会被节点拒收/),
    ).toBeInTheDocument();
    expect(container.querySelectorAll(".ch-valid-pill.bad")).toHaveLength(2);

    // 点击一键恢复后告警立即消失
    await user.click(screen.getByRole("button", { name: "恢复节点硬上限推荐值" }));
    expect(
      screen.queryByText(/当前填写的资源配额低于单安装节点的固定硬上限/),
    ).not.toBeInTheDocument();
    expect(container.querySelectorAll(".ch-valid-pill.bad")).toHaveLength(0);
    expect(memoryInput).toHaveValue(2048);
    expect(diskInput).toHaveValue(10240);
  });

  it("人测策略禁止跳过时不渲染跳过大选项卡片，展示不可跳过提示并支持提交修改反馈", async () => {
    const user = userEvent.setup();
    const commandMock = vi.fn(async () => ({ ok: true }));
    const onSubmitted = vi.fn();
    const hub = createMockHub({ command: commandMock });
    const guard = {
      expected_version: 4,
      expected_control_revision: 1,
      expected_input_validity_revision: 1,
      expected_session_revision: 2,
    };
    const route = "/api/tasks/task-demo-01/human-tests/ht-sess-01";

    const strictRender = render(
      <HumanTestConclusionForm
        hub={hub}
        route={route}
        guard={guard}
        session={createSampleHumanTestSession(false)}
        taskId="task-demo-01"
        current
        assigned
        active
        onSubmitted={onSubmitted}
      />,
    );

    // 仅渲染「通过」和「需要修改」两张单选卡片，不渲染「跳过」卡片
    const radios = screen.getAllByRole("radio");
    expect(radios).toHaveLength(2);
    expect(screen.getByRole("radio", { name: /通过/ })).toBeInTheDocument();
    expect(screen.getByRole("radio", { name: /需要修改/ })).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: /跳过/ })).not.toBeInTheDocument();
    expect(
      screen.getByText("当前任务策略要求必须完成人工测试，不支持跳过"),
    ).toBeInTheDocument();

    // 选择「需要修改」并填写问题摘要后提交
    await user.click(screen.getByRole("radio", { name: /需要修改/ }));
    expect(screen.getByRole("button", { name: "提交修改反馈" })).toBeDisabled();

    await user.type(screen.getByLabelText(/问题摘要/), "导出按钮点击后未触发文件下载");
    const submitBtn = screen.getByRole("button", { name: "提交修改反馈" });
    expect(submitBtn).toBeEnabled();
    await user.click(submitBtn);

    expect(commandMock).toHaveBeenCalledWith(
      `${route}/conclusion`,
      expect.objectContaining({
        ...guard,
        conclusion: "changes_requested",
        skip_reason: null,
        feedback: expect.objectContaining({
          summary: "导出按钮点击后未触发文件下载",
        }),
      }),
      "POST",
      expect.objectContaining({
        lockKey: "human-test:ht-sess-01:conclusion",
      }),
    );
    expect(onSubmitted).toHaveBeenCalledTimes(1);

    // 对照校验：允许跳过时正常渲染「跳过」大选项卡片
    strictRender.unmount();
    render(
      <HumanTestConclusionForm
        hub={hub}
        route={route}
        guard={guard}
        session={createSampleHumanTestSession(true)}
        taskId="task-demo-01"
        current
        assigned
        active
      />,
    );
    expect(screen.getAllByRole("radio")).toHaveLength(3);
    expect(screen.getByRole("radio", { name: /跳过/ })).toBeInTheDocument();
  });

  it("三态 windowTheme 正确解析 system/light/dark 主题，且 syncWindowTheme 清除内联 colorScheme 与背景色", () => {
    const originalMatchMedia = window.matchMedia;
    const root = document.documentElement;
    const prevTheme = root.dataset.theme;
    const prevBg = root.style.backgroundColor;
    const prevColorScheme = root.style.colorScheme;
    invokeMock.mockResolvedValue(undefined);

    try {
      // 默认回退 system，非法存储值同样回退 system
      expect(readThemePreference()).toBe("system");
      localStorage.setItem(THEME_STORAGE_KEY, "invalid-value");
      expect(readThemePreference()).toBe("system");

      saveThemePreference("dark");
      expect(readThemePreference()).toBe("dark");
      saveThemePreference("light");
      expect(readThemePreference()).toBe("light");
      saveThemePreference("system");
      expect(readThemePreference()).toBe("system");

      // resolveTheme 显式值与跟随系统暗/亮偏好
      expect(resolveTheme("light")).toBe("light");
      expect(resolveTheme("dark")).toBe("dark");

      const mockMedia = (matchesDark: boolean) => {
        Object.defineProperty(window, "matchMedia", {
          writable: true,
          configurable: true,
          value: (query: string): MediaQueryList => ({
            matches: query === DARK_MEDIA_QUERY ? matchesDark : false,
            media: query,
            onchange: null,
            addListener: () => {},
            removeListener: () => {},
            addEventListener: () => {},
            removeEventListener: () => {},
            dispatchEvent: () => false,
          }),
        });
      };

      mockMedia(true);
      expect(resolveTheme("system")).toBe("dark");
      mockMedia(false);
      expect(resolveTheme("system")).toBe("light");

      // syncWindowTheme 写入 data-theme、清除内联 backgroundColor / colorScheme 并同步原生窗口
      root.style.backgroundColor = "rgb(255, 255, 255)";
      root.style.colorScheme = "light";
      syncWindowTheme("dark");

      expect(root.dataset.theme).toBe("dark");
      expect(root.style.backgroundColor).toBe("");
      expect(root.style.colorScheme).toBe("");
      expect(invokeMock).toHaveBeenCalledWith("set_window_theme", { theme: "dark" });
    } finally {
      Object.defineProperty(window, "matchMedia", {
        writable: true,
        configurable: true,
        value: originalMatchMedia,
      });
      if (prevTheme === undefined) delete root.dataset.theme;
      else root.dataset.theme = prevTheme;
      root.style.backgroundColor = prevBg;
      root.style.colorScheme = prevColorScheme;
    }
  });
});
