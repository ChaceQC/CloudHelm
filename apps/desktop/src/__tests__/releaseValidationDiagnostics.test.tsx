import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { DeliveryProgress, type DeliveryProgressView } from "../components/DeliveryProgress";
import { retryReleaseValidation } from "../components/flow-launcher";
import { AttentionInboxCard } from "../components/InboxActionCard";
import { OperationDrawerBody } from "../components/OperationDrawerBody";
import { ConversationalWorkspace } from "../components/workspace/ConversationalWorkspace";
import { TaskContextRail } from "../components/workspace/TaskContextRail";
import { TaskThreadSidebar } from "../components/workspace/TaskThreadSidebar";
import { HubClock } from "../lib/hubTime";
import type { AppNavigation } from "../lib/navigation";
import { explainCode, formatTaskAttentionLabel, isClosedTask } from "../lib/status";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import { UxModeProvider } from "../lib/uxMode";
import { OperationPanel } from "../OperationPanel";
import type {
  AgentSessionTimelinePage,
  EngineeringRef,
  InboxTaskAttention,
  Project,
  ProjectOperationDetailView,
  ProjectOperationListView,
  ProjectOverview,
  RepositoryListView,
  SourceRevisionListView,
  Task,
  TaskAgentSummary,
  TaskSummaryItem,
} from "../types";
import type { Hub } from "../useHub";

const FIXED_NOW = Date.parse("2026-12-29T08:00:00Z");

function makeRef(kind: EngineeringRef["kind"], objectId: string): EngineeringRef {
  return {
    kind,
    object_id: objectId,
    revision: "1",
    authority: "hub",
    digest: `sha256:${objectId}`,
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

function createProject(): Project {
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
        release: "after_acceptance",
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
  };
}

function createHub(overrides: Partial<Hub> = {}): Hub {
  const project = createProject();
  const availableActions: ProjectOverview["available_actions"] = [
    "resource.read",
    "project.manage",
    "task.command",
    "task.cancel",
    "operation.query",
  ];
  const overview: ProjectOverview = {
    schema_revision: "overview-r1",
    stream_id: "stream-demo",
    cursor: 12,
    permission_revision: 3,
    captured_at: "2026-12-29T08:00:00Z",
    project,
    available_actions: availableActions,
    counts: {
      tasks_total: 2,
      tasks_active: 0,
      environments_total: 1,
      releases_total: 0,
      plans_total: 0,
      plans_pending_approval: 0,
      incidents_open: 0,
      config_todos_open: 0,
      human_tests_pending: 0,
    },
    environments: [],
  };
  return {
    identity: {
      schema_revision: "identity-r1",
      user_id: "user-linqing",
      username: "linqing",
      display_name: "林清",
      session_id: "sess-01",
      expires_at: "2026-12-29T18:00:00Z",
      access_expires_at: "2026-12-29T08:30:00Z",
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
    environments: [],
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
    now: () => FIXED_NOW,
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
      password_updated_at: "2026-12-29T08:00:00Z",
    })),
    disconnect: vi.fn(async () => {}),
    selectProject: vi.fn(),
    refresh: vi.fn(async () => {}),
    refreshInbox: vi.fn(async () => {}),
    query: vi.fn(async () => ({ items: [], next_cursor: null } as ProjectOperationListView)) as unknown as Hub["query"],
    postRead: vi.fn(async () => ({})) as unknown as Hub["postRead"],
    command: vi.fn(async () => ({ ok: true })),
    submitSecret: vi.fn(async () => ({})) as unknown as Hub["submitSecret"],
    openPreview: vi.fn(async () => {}),
    closePreviews: vi.fn(),
    subscribeServiceLogs: vi.fn(async () => "sub-01"),
    unsubscribeServiceLogs: vi.fn(),
    unsubscribeStream: vi.fn(),
    generation: "gen-1",
    clearError: vi.fn(),
    retry: vi.fn(async () => ({ ok: true })),
    writable: true,
    connectedLive: true,
    can: vi.fn((action: string) => availableActions.includes(action as ProjectOverview["available_actions"][number])),
    whyCannot: vi.fn(() => undefined),
    ...overrides,
  };
}

function createCompletedFailedReleaseTask(overrides: Partial<Task> = {}): Task {
  return {
    task_id: "task-rel-01",
    project_id: "proj-demo",
    delivery_id: "deliv-rel-01",
    title: "修复健康检查端口配置",
    pinned: false,
    pinned_at: null,
    state: "completed",
    version: 6,
    control_revision: 2,
    input_validity_revision: 1,
    declaration: {
      title: "修复健康检查端口配置",
      goal: "确保服务监听 0.0.0.0:8080 并通过发布验证。",
      requirement_ref: makeRef("requirement", "req-01"),
      acceptance_assets_ref: makeRef("acceptance_assets", "acc-01"),
      source_ref: makeRef("source", "src-orders"),
      source_prefix: null,
      target_branch: "refs/heads/main",
      budget: { amount: "20.00", currency: "USD" },
      resource_scope_ref: makeRef("policy", "scope-01"),
      human_test_policy_ref: makeRef("policy", "pol-01"),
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
    completion_report_id: "comp-01",
    input_status: "valid",
    ordinary_progress_closed: true,
    stage: "needs_attention",
    attention: {
      kind: "blocked",
      code: "release_validation_step_unconfirmed",
      summary: "发布前运行验证未通过，未能自动生成 Release。",
      next_action: "查看发布验证失败原因并修复后重新发起验证。",
    },
    work_items: [],
    blockers: [],
    ...overrides,
  };
}

function createCompletedFailedSummary(overrides: Partial<TaskSummaryItem> = {}): TaskSummaryItem {
  return {
    task_id: "task-rel-01",
    project_id: "proj-demo",
    title: "修复健康检查端口配置",
    pinned: false,
    pinned_at: null,
    state: "completed",
    version: 6,
    control_revision: 2,
    input_validity_revision: 1,
    input_status: "valid",
    ordinary_progress_closed: true,
    delivery_id: "deliv-rel-01",
    source_id: "src-orders",
    source_branch: "refs/heads/task-rel-01",
    target_branch: "refs/heads/main",
    stage: "needs_attention",
    workflow: {
      mode: "full",
      after_code: "merge",
      run_build: true,
      run_acceptance: true,
      release_mode: "inherit",
      deployment_binding_ids: null,
    },
    workflow_stages: ["start", "develop", "verify", "merge", "release"],
    attention: {
      kind: "blocked",
      code: "release_validation_step_unconfirmed",
      summary: "发布前运行验证未通过，未能自动生成 Release。",
      next_action: "查看发布验证失败原因并修复后重新发起验证。",
    },
    cancellation: null,
    work_item_count: 1,
    subagent_count: 0,
    active_subagent_count: 0,
    changed_files_count: 2,
    lines_added: 18,
    lines_removed: 4,
    created_at: "2026-12-29T07:00:00Z",
    updated_at: "2026-12-29T07:55:00Z",
    ...overrides,
  };
}

function createFailedReleaseDelivery(overrides: Partial<DeliveryProgressView> = {}): DeliveryProgressView {
  return {
    project_id: "proj-demo",
    delivery_id: "deliv-rel-01",
    origin: "requirement",
    source_id: "task-rel-01",
    source_revision_id: "rev-01",
    source_commit: "abcdef1234567890",
    target_branch: "refs/heads/main",
    project_revision: 5,
    policy: createProject().automation.delivery_policy,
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
    human_test_session_id: null,
    source_push_operation_id: null,
    task_id: "task-rel-01",
    task_state: "completed",
    completion_report_id: "comp-01",
    merge_entry_id: "mq-01",
    merge_state: "merged",
    build_operation_id: "op-build-01",
    build_step: null,
    configuration: null,
    final_check: null,
    release_check: {
      kind: "release_check",
      object_id: "op-rv-failed-01",
      state: "failed",
      action: "verify",
      reason_code: "release_validation_step_unconfirmed",
      resume_by: "项目管理员检查发布验证失败原因后重试",
    },
    release_id: null,
    release_valid: null,
    release_invalid_reasons: [],
    deployments: [],
    related: [],
    actions: [],
    last_completed: {
      kind: "task",
      object_id: "task-rel-01",
      state: "completed",
      action: null,
      reason_code: null,
      resume_by: null,
    },
    current: {
      kind: "release_check",
      object_id: "op-rv-failed-01",
      state: "failed",
      action: "verify",
      reason_code: "release_validation_step_unconfirmed",
      resume_by: "项目管理员检查发布验证失败原因后重试",
    },
    final_result: null,
    ...overrides,
  };
}

function createReleaseCheckOperationDetail(
  diagnostic: Record<string, unknown> | undefined,
  overrides: Partial<ProjectOperationDetailView["summary"]> = {},
): ProjectOperationDetailView {
  return {
    summary: {
      operation_id: "op-rv-failed-01",
      kind: "release_check",
      owner_kind: "task",
      owner_id: "task-rel-01",
      command_id: "cmd-rv-01",
      record_id: "rec-rv-01",
      authorization_action: "project.manage",
      input_version: "in-v1",
      control_revision: 2,
      owner_name: "修复健康检查端口配置",
      object_id: null,
      object_name: null,
      task_id: "task-rel-01",
      delivery_id: "deliv-rel-01",
      action: "verify",
      state: "failed",
      code: "release_validation_step_unconfirmed",
      summary: "发布验证在健康检查阶段失败",
      created_at: "2026-12-29T07:50:00Z",
      updated_at: "2026-12-29T07:55:00Z",
      ...overrides,
    },
    detail: {
      state: "failed",
      stage: "verify",
      reason_code: "release_validation_step_unconfirmed",
      revoked_reason: null,
      build_operation_id: "op-build-01",
      delivery_id: "deliv-rel-01",
      ...(diagnostic ? { diagnostic } : {}),
    },
  };
}

describe("发布验证错误词典与提醒标签（status.ts）", () => {
  it("explainCode 为全部发布验证与远端运行错误码返回自然中文说明而非英文原码", () => {
    const stepUnconfirmed = explainCode("release_validation_step_unconfirmed");
    expect(stepUnconfirmed.title).toBe("发布验证步骤未确认");
    expect(stepUnconfirmed.description).toContain("临时验证容器");
    expect(stepUnconfirmed.hint).toContain("容器日志");

    const allCodes = [
      "release_validation_step_unconfirmed",
      "release_validation_service_unconfirmed",
      "release_validation_health_incomplete",
      "release_validation_migration_unconfirmed",
      "release_validation_cleanup_unconfirmed",
      "release_validation_state_changed",
      "release_validation_reconciliation_required",
      "release_validation_failed",
      "release_validation_revoked",
      "release_autopilot_failed",
      "release_action_required",
      "remote_health_failed",
      "remote_service_failed",
    ];
    for (const code of allCodes) {
      const explained = explainCode(code);
      expect(explained.title).not.toBe(code);
      expect(explained.title).not.toBe("操作未能完成");
      expect(explained.title).toMatch(/[\u4e00-\u9fff]/);
      expect(explained.hint).toBeTruthy();
    }
  });

  it("formatTaskAttentionLabel 结合任务状态与错误码区分发布验证失败与普通暂停", () => {
    expect(
      formatTaskAttentionLabel(
        { kind: "blocked", code: "release_validation_step_unconfirmed" },
        "completed",
      ),
    ).toBe("发布验证未通过");
    expect(
      formatTaskAttentionLabel(
        { kind: "blocked", code: "release_validation_revoked" },
        "completed",
      ),
    ).toBe("发布验证已撤销");
    expect(
      formatTaskAttentionLabel(
        { kind: "operation_unknown", code: "release_validation_cleanup_unconfirmed" },
        "completed",
      ),
    ).toBe("验证清理待核对");
    expect(
      formatTaskAttentionLabel(
        { kind: "blocked", code: "release_autopilot_failed" },
        "completed",
      ),
    ).toBe("自动打包失败");
    expect(
      formatTaskAttentionLabel(
        { kind: "blocked", code: "release_action_required" },
        "completed",
      ),
    ).toBe("自动打包失败");
    expect(
      formatTaskAttentionLabel({ kind: "blocked", code: "other_post_complete_issue" }, "completed"),
    ).toBe("发布验证未通过");

    // 普通未完成任务仍保留原有标签
    expect(formatTaskAttentionLabel({ kind: "paused", code: "user_paused" }, "paused")).toBe("任务已暂停");
    expect(formatTaskAttentionLabel({ kind: "blocked", code: "verification_failed" }, "active")).toBe("流程已暂停");
    expect(formatTaskAttentionLabel({ kind: "merge_conflict", code: "merge_conflict" }, "active")).toBe("合并冲突待处理");
  });

  it("isClosedTask：未完成发布全流程的任务不能归入已收尾", () => {
    // 真正收尾：已取消，或 completed + stage=done + 无待处理提醒
    expect(isClosedTask({ state: "cancelled", stage: "done", attention: null })).toBe(true);
    expect(isClosedTask({ state: "completed", stage: "done", attention: null })).toBe(true);

    // 仍在准备发布或发布验证失败：仍归「进行中」
    expect(isClosedTask({ state: "completed", stage: "preparing_release", attention: null })).toBe(false);
    expect(
      isClosedTask({
        state: "completed",
        stage: "needs_attention",
        attention: { kind: "blocked", code: "release_validation_step_unconfirmed" },
      }),
    ).toBe(false);
    expect(
      isClosedTask({
        state: "completed",
        stage: "done",
        attention: { kind: "blocked", code: "release_validation_failed" },
      }),
    ).toBe(false);

    // 常规进行中任务
    expect(isClosedTask({ state: "active", stage: "developing", attention: null })).toBe(false);
    expect(isClosedTask({ state: "paused", stage: "needs_attention", attention: null })).toBe(false);
  });
});

describe("已收尾任务发布验证失败的侧边栏、检查器与工作台交互", () => {
  it("TaskThreadSidebar 对已收尾发布失败任务显示『发布验证未通过』与柔和警示圆点，不显示『流程已暂停』", () => {
    const hub = createHub();
    const closedTask = createCompletedFailedSummary();

    const { container } = render(
      <HubClock value={() => FIXED_NOW}>
        <UxModeProvider>
          <TaskThreadSidebar
            hub={hub}
            page="tasks"
            collapsed={false}
            isOverlay={false}
            connected
            hasProject
            creatingMode={false}
            selectedTaskId={closedTask.task_id}
            search=""
            isSearching={false}
            activeTasks={[]}
            activeLoading={false}
            activeLoadingMore={false}
            activeHasMore={false}
            activeError=""
            closedTasks={[closedTask]}
            closedTotalCount={1}
            closedExpanded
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
        </UxModeProvider>
      </HubClock>,
    );

    expect(screen.getByText("发布验证未通过")).toBeInTheDocument();
    expect(screen.queryByText("流程已暂停")).not.toBeInTheDocument();
    const dot = container.querySelector(".ch-ws-task-row .ch-ws-dot");
    expect(dot).not.toBeNull();
    expect(dot).toHaveClass("warn");
    expect(dot).not.toHaveClass("success");
    expect(dot).not.toHaveClass("info");
  });

  it("TaskContextRail 对已完成发布失败任务不显示误导文案，点击『查看验证失败原因』直达 release_check 操作", async () => {
    const user = userEvent.setup();
    const hub = createHub();
    const nav = createNav();
    const task = createCompletedFailedReleaseTask();
    const delivery = createFailedReleaseDelivery();

    render(
      <HubClock value={() => FIXED_NOW}>
        <UxModeProvider>
          <TaskContextRail
            hub={hub}
            task={task}
            summaryItem={createCompletedFailedSummary()}
            mergeView={null}
            reports={[]}
            reworkIssues={[]}
            humanTests={[]}
            delivery={delivery}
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

    const statusCard = screen.getByRole("region", { name: "任务状态与控制" });
    expect(within(statusCard).queryByText("需要你处理")).not.toBeInTheDocument();
    expect(within(statusCard).queryByText("流程已暂停")).not.toBeInTheDocument();
    expect(within(statusCard).getByText("已完成 · 待处理发布")).toBeInTheDocument();
    expect(within(statusCard).getByText("发布验证未通过")).toBeInTheDocument();

    await user.click(within(statusCard).getByRole("button", { name: "查看验证失败原因" }));
    expect(nav.openOperation).toHaveBeenCalledWith({
      kind: "release_check",
      operationId: "op-rv-failed-01",
      autoQuery: true,
    });

    await user.click(within(statusCard).getByRole("button", { name: "查看交付进度" }));
    expect(nav.openDelivery).toHaveBeenCalledWith("deliv-rel-01");
  });

  it("TaskContextRail 在无 release_check 操作时按交付进度、版本库依次回退", async () => {
    const user = userEvent.setup();
    const hub = createHub();
    const nav = createNav();

    const baseProps = {
      hub,
      summaryItem: createCompletedFailedSummary(),
      mergeView: null,
      reports: [],
      reworkIssues: [],
      humanTests: [],
      collapsed: false,
      isOverlay: false,
      starting: false,
      toggling: false,
      canOpenDiff: false,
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
    };

    const { rerender } = render(
      <HubClock value={() => FIXED_NOW}>
        <UxModeProvider>
          <TaskContextRail
            {...baseProps}
            task={createCompletedFailedReleaseTask()}
            delivery={createFailedReleaseDelivery({ release_check: null })}
          />
        </UxModeProvider>
      </HubClock>,
    );

    const statusCard = screen.getByRole("region", { name: "任务状态与控制" });
    expect(within(statusCard).queryByRole("button", { name: "查看验证失败原因" })).not.toBeInTheDocument();
    await user.click(within(statusCard).getByRole("button", { name: "查看交付进度" }));
    expect(nav.openDelivery).toHaveBeenCalledWith("deliv-rel-01");

    rerender(
      <HubClock value={() => FIXED_NOW}>
        <UxModeProvider>
          <TaskContextRail
            {...baseProps}
            task={createCompletedFailedReleaseTask({ delivery_id: null })}
            delivery={null}
          />
        </UxModeProvider>
      </HubClock>,
    );

    await user.click(within(statusCard).getByRole("button", { name: "前往版本库" }));
    expect(nav.openDeploy).toHaveBeenCalledWith(undefined, "releases");
  });

  it("AttentionInboxCard 对已完成任务的发布验证失败显示『发布验证未通过』而非『流程已暂停』", () => {
    const hub = createHub();
    const nav = createNav();
    const item: InboxTaskAttention = {
      task_id: "task-rel-01",
      delivery_id: "deliv-rel-01",
      title: "修复健康检查端口配置",
      state: "completed",
      version: 6,
      control_revision: 2,
      input_validity_revision: 1,
      input_status: "valid",
      attention: {
        kind: "blocked",
        code: "release_validation_step_unconfirmed",
        summary: "发布前运行验证未通过，未能自动生成 Release。",
        next_action: "查看发布验证失败原因并修复后重新发起验证。",
      },
    };

    render(
      <UxModeProvider>
        <AttentionInboxCard hub={hub} item={item} nav={nav} />
      </UxModeProvider>,
    );

    expect(screen.getByText("发布验证未通过")).toBeInTheDocument();
    expect(screen.queryByText("流程已暂停")).not.toBeInTheDocument();
  });
});

describe("操作详情与交付进度展示发布验证失败诊断与容器日志", () => {
  it("OperationDrawerBody 清晰渲染带 detail.diagnostic 的失败步骤、退出码、OOM 标记与可复制容器日志", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn(async () => {});
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    const detailView = createReleaseCheckOperationDetail({
      schema_revision: "release-validation-diag-r1",
      failed_step: "health_verify",
      step_label: "健康与运行验证",
      reason_code: "release_validation_step_unconfirmed",
      underlying_reason_code: "remote_health_failed",
      summary: "api 服务在健康检查阶段持续返回 503，未能在 30 秒内就绪。",
      services: [
        {
          service: "api",
          state: "exited",
          exit_code: 137,
          oom_killed: true,
          health_status: "unhealthy",
          error: "GET http://127.0.0.1:8080/healthz 拒绝连接",
          logs_tail: "2026-12-29T07:54:50Z ERROR listen tcp :8080: permission denied\nexit status 137",
        },
      ],
    });

    const hub = createHub({
      query: vi.fn(async (route: string) => {
        if (route.includes("/operations/op-rv-failed-01")) return detailView;
        return { items: [], next_cursor: null } as ProjectOperationListView;
      }) as unknown as Hub["query"],
    });
    const nav = createNav();

    render(
      <HubClock value={() => FIXED_NOW}>
        <UxModeProvider>
          <OperationDrawerBody
            hub={hub}
            target={{ kind: "release_check", operationId: "op-rv-failed-01", autoQuery: true }}
            nav={nav}
            onClose={vi.fn()}
          />
        </UxModeProvider>
      </HubClock>,
    );

    const diagRegion = await screen.findByRole("alert", { name: "发布验证失败原因" });
    expect(within(diagRegion).getByText("发布验证步骤未确认")).toBeInTheDocument();
    expect(within(diagRegion).getByText("api 服务在健康检查阶段持续返回 503，未能在 30 秒内就绪。")).toBeInTheDocument();
    expect(within(diagRegion).getByText("健康与运行验证")).toBeInTheDocument();
    expect(within(diagRegion).getByText("容器健康检查失败")).toBeInTheDocument();
    expect(within(diagRegion).getByText("remote_health_failed")).toBeInTheDocument();
    expect(within(diagRegion).getByText("api")).toBeInTheDocument();
    expect(within(diagRegion).getByText("退出码 137")).toBeInTheDocument();
    expect(within(diagRegion).getByText("内存超限 (OOM)")).toBeInTheDocument();
    expect(within(diagRegion).getByText("健康状态：不健康")).toBeInTheDocument();
    expect(within(diagRegion).getByText(/listen tcp :8080: permission denied/)).toBeInTheDocument();

    await user.click(within(diagRegion).getByRole("button", { name: "复制日志" }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(
        "2026-12-29T07:54:50Z ERROR listen tcp :8080: permission denied\nexit status 137",
      );
    });
    expect(within(diagRegion).getByRole("button", { name: "已复制" })).toBeInTheDocument();
  });

  it("OperationPanel 优雅兼容历史无 diagnostic 的发布验证失败记录并展示升级提示", async () => {
    const legacyDetail = createReleaseCheckOperationDetail(undefined);
    const hub = createHub({
      query: vi.fn(async (route: string) => {
        if (route.includes("/operations/op-rv-failed-01")) return legacyDetail;
        return { items: [], next_cursor: null } as ProjectOperationListView;
      }) as unknown as Hub["query"],
    });
    const nav = createNav();

    render(
      <HubClock value={() => FIXED_NOW}>
        <UxModeProvider>
          <OperationPanel
            hub={hub}
            jumpTarget={{ kind: "release_check", operationId: "op-rv-failed-01", autoQuery: true, nonce: 1 }}
            nav={nav}
          />
        </UxModeProvider>
      </HubClock>,
    );

    const diagRegion = await screen.findByRole("alert", { name: "发布验证失败原因" });
    expect(within(diagRegion).getByText("发布验证步骤未确认")).toBeInTheDocument();
    expect(within(diagRegion).getByText(/临时验证容器在启动服务或健康检查阶段未通过确认/)).toBeInTheDocument();
    expect(
      within(diagRegion).getByText("该记录产生于日志留证升级前，重新发起一次发布验证即可捕获完整容器日志。"),
    ).toBeInTheDocument();
  });

  it("DeliveryProgress 在 release_check 失败时展示中文失败说明并直接提供『查看失败原因』入口", async () => {
    const user = userEvent.setup();
    const hub = createHub();
    const nav = createNav();
    const delivery = createFailedReleaseDelivery();

    render(
      <UxModeProvider>
        <DeliveryProgress hub={hub} delivery={delivery} nav={nav} />
      </UxModeProvider>,
    );

    expect(screen.getByText("发布验证：发布验证步骤未确认")).toBeInTheDocument();
    expect(screen.getAllByText(/临时验证容器在启动服务或健康检查阶段未通过确认/).length).toBeGreaterThan(0);

    const buttons = screen.getAllByRole("button", { name: "查看失败原因" });
    expect(buttons.length).toBeGreaterThan(0);
    await user.click(buttons[0]);
    expect(nav.openOperation).toHaveBeenCalledWith({
      kind: "release_check",
      operationId: "op-rv-failed-01",
      autoQuery: true,
    });
  });
});

function createSampleRepositories(): RepositoryListView {
  return {
    items: [
      {
        repository_id: "repo-orders",
        project_id: "proj-demo",
        source_revision: 3,
        kind: "managed_bare",
        repository_url: null,
        credential_id: null,
        target_branch: "refs/heads/main",
        subdirectory: "",
        latest_source_revision_id: "rev-01",
        latest_commit: "abcdef1234567890abcdef1234567890abcdef12",
        source: {
          schema_revision: "workspace-git-r1",
          project_id: "proj-demo",
          source_id: "src-orders",
          source_revision: 3,
          kind: "managed_bare",
          target_branch: "refs/heads/main",
          source_prefix: "",
          object_format: "sha1",
          access_mode: "read_write",
        },
        latest_commit_summary: null,
        registered_at: "2026-12-29T06:00:00Z",
        updated_at: "2026-12-29T07:45:00Z",
      },
    ],
  };
}

function createSampleSourceRevisions(): SourceRevisionListView {
  return {
    items: [
      {
        source_revision_id: "rev-01",
        project_id: "proj-demo",
        repository_id: "repo-orders",
        branch: "refs/heads/main",
        commit_sha: "abcdef1234567890abcdef1234567890abcdef12",
        subdirectory: "",
        tree_id: "1111222233334444555566667777888899990000",
        file_manifest_digest: "sha256:manifest-01",
        git_ref: "refs/heads/main",
        origin_kind: "merge",
        origin_operation_id: "op-merge-01",
        digest: "sha256:rev-01",
        created_at: "2026-12-29T07:45:00Z",
        source_ref: {
          kind: "source",
          object_id: "src-orders",
          revision: "abcdef1234567890abcdef1234567890abcdef12",
          authority: "projects",
          digest: "sha256:manifest-01",
          digest_algorithm: "sha256",
        },
        commit_summary: null,
      },
    ],
  };
}

function createCompletedAgentSummary(): TaskAgentSummary {
  return {
    task_id: "task-rel-01",
    project_id: "proj-demo",
    state: "completed",
    version: 6,
    control_revision: 2,
    input_validity_revision: 1,
    input_status: "valid",
    ordinary_progress_closed: true,
    work_items: [],
    sessions: [
      {
        session_id: "sess-primary-01",
        version: 4,
        state: "completed",
        parent_session_id: null,
        session_kind: "primary",
        title: "主开发会话",
        work_item_id: null,
        policy: null,
        last_activity_at: "2026-12-29T07:45:00Z",
        last_context_tokens: 1200,
        last_context_window_tokens: 128000,
        last_output_tps: 42,
        last_metrics: null,
        cumulative_usage: null,
        runs: [],
      },
    ],
    waits: [],
    budget: {
      currency: "USD",
      budget_limit: "20.00",
      known_calculated_cost: "1.20",
      known_billed_cost: null,
      effective_budget_cost: "1.20",
      remaining_budget: "18.80",
      unknown_request_count: 0,
      unknown_reserved_cost: "0",
    },
    fees: {
      scope: "listed_runs",
      currency: "USD",
      known_calculated_cost: "1.20",
      known_billed_cost: null,
      unknown_request_count: 0,
      unknown_reserved_cost: "0",
      effective_budget_cost: "1.20",
    },
    truncated: false,
  };
}

describe("发布验证失败后的直接恢复动作（重试验证与交给 AI 修复）", () => {
  it("TaskContextRail 渲染『重试发布验证』与『交给 AI 修复』，并在 task_merge + acceptance=none 时发出正确重试请求", async () => {
    const user = userEvent.setup();
    const detailNoAcceptance = createReleaseCheckOperationDetail(undefined);
    detailNoAcceptance.detail.source_kind = "task_merge";
    detailNoAcceptance.detail.acceptance_ref = {
      kind: "evidence",
      object_id: "build-verified-op-build-01",
      revision: "build-verified-r1",
      authority: "integration",
      digest: "sha256:build-verified",
      digest_algorithm: "sha256",
    };

    const command = vi.fn<Hub["command"]>(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-retry-01",
        idempotency_key: "idem-retry-01",
        status: 202,
        result: { operation_id: "release-validation-retry-01", delivery_id: "deliv-rel-01" },
      },
    }));
    const onRefreshAgent = vi.fn();
    const hub = createHub({
      command,
      query: vi.fn(async (route: string) => {
        if (route.includes("/operations/op-rv-failed-01")) return detailNoAcceptance;
        return { items: [], next_cursor: null } as ProjectOperationListView;
      }) as unknown as Hub["query"],
    });
    const nav = createNav();

    render(
      <HubClock value={() => FIXED_NOW}>
        <UxModeProvider>
          <TaskContextRail
            hub={hub}
            task={createCompletedFailedReleaseTask()}
            summaryItem={createCompletedFailedSummary()}
            mergeView={null}
            reports={[]}
            reworkIssues={[]}
            humanTests={[]}
            delivery={createFailedReleaseDelivery()}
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
            onRefreshAgent={onRefreshAgent}
          />
        </UxModeProvider>
      </HubClock>,
    );

    const statusCard = screen.getByRole("region", { name: "任务状态与控制" });
    const retryBtn = within(statusCard).getByRole("button", { name: "重试发布验证" });
    const aiFixBtn = within(statusCard).getByRole("button", { name: "交给 AI 修复" });
    expect(retryBtn).toBeInTheDocument();
    expect(aiFixBtn).toBeInTheDocument();

    await user.click(retryBtn);
    await waitFor(() => {
      expect(command).toHaveBeenCalledTimes(1);
    });
    const [route, payload, method] = command.mock.calls[0];
    expect(route).toBe("/api/projects/proj-demo/release-validations");
    expect(method).toBe("POST");
    expect(payload).toEqual({
      build_operation_id: "op-build-01",
      source_kind: "task_merge",
      expected_project_revision: 5,
      delivery_id: "deliv-rel-01",
    });
    expect(payload).not.toHaveProperty("report_id");
    expect(payload).not.toHaveProperty("source_acceptance_id");
    expect(onRefreshAgent).toHaveBeenCalledTimes(1);
    expect(await within(statusCard).findByText("已重新发起发布验证")).toBeInTheDocument();
  });

  it("OperationDrawerBody 支持点击『带着日志交给 AI 修复』自动拼接诊断日志创建修复任务并跳入新任务，且支持重试切换到新操作", async () => {
    const user = userEvent.setup();
    const detailWithDiag = createReleaseCheckOperationDetail({
      schema_revision: "release-validation-diag-r1",
      failed_step: "health_verify",
      step_label: "健康与运行验证",
      reason_code: "release_validation_step_unconfirmed",
      underlying_reason_code: "remote_health_failed",
      summary: "api 服务在健康检查阶段持续返回 503。",
      services: [
        {
          service: "api",
          state: "exited",
          exit_code: 137,
          oom_killed: true,
          health_status: "unhealthy",
          error: "GET http://127.0.0.1:8080/healthz 拒绝连接",
          logs_tail: "ERROR bind tcp [::]:8080 permission denied\nexit status 137",
        },
      ],
    });
    detailWithDiag.detail.source_kind = "task_merge";
    detailWithDiag.detail.acceptance_ref = {
      kind: "evidence",
      object_id: "report-verified-02",
      revision: "verification-r2",
      authority: "integration",
      digest: "sha256:report-02",
      digest_algorithm: "sha256",
    };

    const retriedDetail = createReleaseCheckOperationDetail(undefined, {
      operation_id: "op-rv-retry-02",
      state: "queued",
      code: null,
      summary: "发布验证已入队",
    });
    retriedDetail.detail.state = "queued";

    const command = vi.fn<Hub["command"]>(async route => {
      if (route.endsWith("/project-tasks")) {
        return {
          ok: true,
          receipt: {
            command_id: "cmd-fix-01",
            idempotency_key: "idem-fix-01",
            status: 201,
            result: { task: { task_id: "task-ai-fix-01" } },
          },
        };
      }
      return {
        ok: true,
        receipt: {
          command_id: "cmd-rv-retry-02",
          idempotency_key: "idem-rv-retry-02",
          status: 202,
          result: { operation_id: "op-rv-retry-02", delivery_id: "deliv-rel-01" },
        },
      };
    });

    const hub = createHub({
      command,
      query: vi.fn(async (route: string) => {
        if (route.includes("/operations/op-rv-failed-01")) return detailWithDiag;
        if (route.includes("/operations/op-rv-retry-02")) return retriedDetail;
        if (route.endsWith("/repositories")) return createSampleRepositories();
        if (route.includes("/source-revisions")) return createSampleSourceRevisions();
        return { items: [], next_cursor: null } as ProjectOperationListView;
      }) as unknown as Hub["query"],
    });
    const nav = createNav();
    const onClose = vi.fn();

    render(
      <HubClock value={() => FIXED_NOW}>
        <UxModeProvider>
          <OperationDrawerBody
            hub={hub}
            target={{ kind: "release_check", operationId: "op-rv-failed-01", autoQuery: true }}
            nav={nav}
            onClose={onClose}
          />
        </UxModeProvider>
      </HubClock>,
    );

    const diagRegion = await screen.findByRole("alert", { name: "发布验证失败原因" });
    const aiFixBtn = within(diagRegion).getByRole("button", { name: "带着日志交给 AI 修复" });
    const retryBtn = within(diagRegion).getByRole("button", { name: "重试发布验证" });

    // 先验证带着日志交给 AI 修复
    await user.click(aiFixBtn);
    await waitFor(() => {
      expect(nav.openTask).toHaveBeenCalledWith("task-ai-fix-01");
    });
    expect(onClose).toHaveBeenCalledTimes(1);

    const createCall = command.mock.calls.find(([r]) => r === "/api/projects/proj-demo/project-tasks");
    expect(createCall).toBeDefined();
    const createPayload = createCall![1];
    expect(createPayload.title).toBe("修复发布验证失败：修复健康检查端口配置");
    expect(createPayload.resource_policy).toBe("project-development");
    expect(createPayload.human_test).toBe("disabled");
    expect(createPayload.follow_latest).toBe(true);
    expect(createPayload.expected_project_revision).toBe(5);
    expect(createPayload.source_ref).toEqual({
      kind: "source",
      object_id: "src-orders",
      revision: "abcdef1234567890abcdef1234567890abcdef12",
      authority: "projects",
      digest: "sha256:manifest-01",
      digest_algorithm: "sha256",
    });
    const goal = String(createPayload.goal ?? "");
    expect(goal).toContain("健康与运行验证");
    expect(goal).toContain("remote_health_failed");
    expect(goal).toContain("退出码 137");
    expect(goal).toContain("ERROR bind tcp [::]:8080 permission denied");

    // 再验证点击重试发布验证（含 verification-r2 报告）并自动切换到新操作详情
    await user.click(retryBtn);
    await waitFor(() => {
      expect(command).toHaveBeenCalledWith(
        "/api/projects/proj-demo/release-validations",
        {
          build_operation_id: "op-build-01",
          source_kind: "task_merge",
          report_id: "report-verified-02",
          expected_project_revision: 5,
          delivery_id: "deliv-rel-01",
        },
        "POST",
        expect.objectContaining({ suppressErrorToast: true }),
      );
    });
    await waitFor(() => {
      expect(hub.query).toHaveBeenCalledWith("/api/projects/proj-demo/operations/op-rv-retry-02");
    });
  });

  it("DeliveryProgress 在发布验证失败告警中提供『重试发布验证』与『交给 AI 修复』并触发回调", async () => {
    const user = userEvent.setup();
    const onRefresh = vi.fn();
    const onCloseDrawer = vi.fn();
    const command = vi.fn(async (route: string) => {
      if (route.endsWith("/project-tasks")) {
        return {
          ok: true,
          receipt: {
            command_id: "cmd-fix-deliv",
            idempotency_key: "idem-fix-deliv",
            status: 201,
            result: { task_id: "task-ai-fix-deliv" },
          },
        };
      }
      return {
        ok: true,
        receipt: {
          command_id: "cmd-retry-deliv",
          idempotency_key: "idem-retry-deliv",
          status: 202,
          result: { operation_id: "op-rv-retry-deliv", delivery_id: "deliv-rel-01" },
        },
      };
    });

    const hub = createHub({
      command,
      query: vi.fn(async (route: string) => {
        if (route.endsWith("/repositories")) return createSampleRepositories();
        if (route.includes("/source-revisions")) return createSampleSourceRevisions();
        return { items: [], next_cursor: null } as ProjectOperationListView;
      }) as unknown as Hub["query"],
    });
    const nav = createNav();

    render(
      <UxModeProvider>
        <DeliveryProgress
          hub={hub}
          delivery={createFailedReleaseDelivery()}
          nav={nav}
          onRefresh={onRefresh}
          onCloseDrawer={onCloseDrawer}
        />
      </UxModeProvider>,
    );

    const retryBtn = screen.getByRole("button", { name: "重试发布验证" });
    const aiFixBtn = screen.getByRole("button", { name: "交给 AI 修复" });
    expect(retryBtn).toBeInTheDocument();
    expect(aiFixBtn).toBeInTheDocument();

    await user.click(retryBtn);
    await waitFor(() => {
      expect(onRefresh).toHaveBeenCalledTimes(1);
    });
    expect(command).toHaveBeenCalledWith(
      "/api/projects/proj-demo/release-validations",
      expect.objectContaining({
        build_operation_id: "op-build-01",
        source_kind: "task_merge",
        delivery_id: "deliv-rel-01",
      }),
      "POST",
      expect.anything(),
    );

    await user.click(aiFixBtn);
    await waitFor(() => {
      expect(nav.openTask).toHaveBeenCalledWith("task-ai-fix-deliv");
    });
    expect(onCloseDrawer).toHaveBeenCalledTimes(1);
  });

  it("ConversationalWorkspace 底部只读提示栏展示『重试发布验证』『一键交给 AI 修复』并保留『新建后续任务』", async () => {
    const user = userEvent.setup();
    const task = createCompletedFailedReleaseTask();
    const delivery = createFailedReleaseDelivery();
    const agent = createCompletedAgentSummary();
    const timeline: AgentSessionTimelinePage = {
      session_id: "sess-primary-01",
      task_id: task.task_id,
      next_cursor: 0,
      has_more: false,
      prev_cursor: null,
      has_older: false,
      latest_turn_seq: 0,
      stream_cursor: 0,
      items: [],
      pending_inputs: [],
    };
    const detailWithDiag = createReleaseCheckOperationDetail({
      failed_step: "service_update",
      step_label: "启动项目服务",
      reason_code: "release_validation_step_unconfirmed",
      summary: "nginx 容器无法绑定 80 端口。",
      services: [
        {
          service: "web",
          state: "exited",
          exit_code: 1,
          logs_tail: "nginx: [emerg] bind() to [::]:80 failed (97: Address family not supported)",
        },
      ],
    });

    const command = vi.fn<Hub["command"]>(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-ws-fix",
        idempotency_key: "idem-ws-fix",
        status: 201,
        result: { task: { task_id: "task-ai-fix-ws" } },
      },
    }));

    const hub = createHub({
      command,
      query: vi.fn(async (route: string) => {
        if (route === "/api/tasks/task-rel-01") return task;
        if (route === "/api/tasks/task-rel-01/agent-summary") return agent;
        if (route.includes("/timeline")) return timeline;
        if (route.includes("/deliveries/deliv-rel-01")) return delivery;
        if (route.includes("/operations/op-rv-failed-01")) return detailWithDiag;
        if (route.endsWith("/repositories")) return createSampleRepositories();
        if (route.includes("/source-revisions")) return createSampleSourceRevisions();
        if (route.includes("/verifications")) return { items: [] };
        if (route.includes("/rework")) return { issues: [] };
        if (route.includes("/human-tests")) return [];
        if (route.includes("/merge-queue")) return { candidates: [], entries: [] };
        if (route.includes("/model-configs")) {
          return {
            project_configs: [],
            global_configs: [],
            effective_default: null,
            can_manage_project: true,
          };
        }
        return { items: [], next_cursor: null };
      }) as unknown as Hub["query"],
    });
    const nav = createNav();
    const onStartNewTask = vi.fn();

    render(
      <HubClock value={() => FIXED_NOW}>
        <UxModeProvider>
          <ConversationalWorkspace
            hub={hub}
            nav={nav}
            taskId={task.task_id}
            summaryItem={createCompletedFailedSummary()}
            creatingMode={false}
            createFocusSignal={0}
            inspectorCollapsed
            inspectorIsOverlay={false}
            onTaskCreated={vi.fn()}
            onStartNewTask={onStartNewTask}
            onOpenRawDeclaration={vi.fn()}
            onCloseInspectorOverlay={vi.fn()}
          />
        </UxModeProvider>
      </HubClock>,
    );

    const aiFixBtn = await screen.findByRole("button", { name: "一键交给 AI 修复" });
    expect(screen.getByRole("button", { name: "重试发布验证" })).toBeInTheDocument();
    const newTaskBtn = screen.getByRole("button", { name: "新建后续任务" });

    await user.click(newTaskBtn);
    expect(onStartNewTask).toHaveBeenCalledTimes(1);

    await user.click(aiFixBtn);
    await waitFor(() => {
      expect(nav.openTask).toHaveBeenCalledWith("task-ai-fix-ws");
    });
    const createCall = command.mock.calls.find(([r]) => r === "/api/projects/proj-demo/project-tasks");
    expect(createCall).toBeDefined();
    expect(String(createCall![1].goal)).toContain(
      "Address family not supported",
    );
  });

  it("retryReleaseValidation 支持 source_revision 验收引用与缺失构建操作时的 deliveries 兜底", async () => {
    const command = vi.fn(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-src",
        idempotency_key: "idem-src",
        status: 202,
        result: { operation_id: "op-rv-src-02", delivery_id: "deliv-src-02" },
      },
    }));
    const hub = createHub({ command });

    const srcDetail = createReleaseCheckOperationDetail(undefined, {
      owner_kind: "project",
      owner_id: "proj-demo",
      task_id: null,
      delivery_id: "deliv-src-01",
    });
    srcDetail.detail = {
      state: "failed",
      source_kind: "source_revision",
      build_operation_id: "op-build-src-01",
      delivery_id: "deliv-src-01",
      acceptance_ref: {
        kind: "evidence",
        object_id: "src-acc-01",
        revision: "source-acceptance-r1",
        authority: "releases",
        digest: "sha256:src-acc",
        digest_algorithm: "sha256",
      },
    };

    const res1 = await retryReleaseValidation({
      hub,
      projectId: "proj-demo",
      detailView: srcDetail,
    });
    expect(res1).toEqual({
      ok: true,
      operationId: "op-rv-src-02",
      deliveryId: "deliv-src-02",
    });
    expect(command).toHaveBeenLastCalledWith(
      "/api/projects/proj-demo/release-validations",
      {
        build_operation_id: "op-build-src-01",
        source_kind: "source_revision",
        source_acceptance_id: "src-acc-01",
        expected_project_revision: 5,
        delivery_id: "deliv-src-01",
      },
      "POST",
      expect.anything(),
    );

    // 缺少 build_operation_id 时优雅兜底 POST /deliveries
    const res2 = await retryReleaseValidation({
      hub,
      projectId: "proj-demo",
      delivery: createFailedReleaseDelivery({
        build_operation_id: null,
        build_step: null,
        release_check: null,
        source_revision_id: "rev-fallback-01",
      }),
    });
    expect(res2.ok).toBe(true);
    expect(res2.fallbackToDelivery).toBe(true);
    expect(command).toHaveBeenLastCalledWith(
      "/api/projects/proj-demo/deliveries",
      {
        source_revision_id: "rev-fallback-01",
        auto_run_acceptance: true,
      },
      "POST",
      expect.anything(),
    );
  });
});
