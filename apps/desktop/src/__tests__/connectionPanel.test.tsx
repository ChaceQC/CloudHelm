import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HubError } from "../api";
import { ConnectionPanel } from "../ConnectionPanel";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import { UxModeProvider } from "../lib/uxMode";
import type { Identity, PairingCodeResult, ProjectOverview } from "../types";
import type { Hub } from "../useHub";

function createSampleOverview(): ProjectOverview {
  return {
    schema_revision: "overview-r1",
    stream_id: "stream-demo",
    cursor: 18,
    permission_revision: 3,
    captured_at: "2026-12-28T02:00:00Z",
    project: {
      schema_revision: "identity-r1",
      project_id: "proj-demo",
      name: "订单中心",
      owner_user_id: "user-linqing",
      revision: 4,
      permission_revision: 3,
      policy_revision: 1,
      automation: {
        default_budget_amount: "20.00",
        default_budget_currency: "USD",
        default_collaboration_mode: "single",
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
          incident_actions: ["investigate", "restart"],
          auto_close_resolved_incidents: false,
        },
        web_access_enabled: false,
        web_allowed_domains: [],
        default_human_test: "required",
        default_human_test_skip_allowed: false,
      },
    },
    available_actions: ["resource.read", "task.command", "project.manage"],
    counts: {
      tasks_total: 2,
      tasks_active: 1,
      environments_total: 1,
      releases_total: 1,
      plans_total: 0,
      plans_pending_approval: 0,
      incidents_open: 0,
      config_todos_open: 0,
      human_tests_pending: 0,
    },
    environments: [],
  };
}

function createSampleIdentity(): Identity {
  return {
    schema_revision: "identity-r1",
    user_id: "user-linqing",
    display_name: "林清",
    session_id: "sess-desktop-01",
    expires_at: "2026-12-28T10:00:00Z",
  };
}

function createMockHub(overrides: Partial<Hub> = {}): Hub {
  return {
    identity: null,
    projects: [],
    projectsNextCursor: null,
    loadingMoreProjects: false,
    loadMoreProjects: vi.fn(async () => {}),
    reloadProjects: vi.fn(async () => {}),
    selectedProjectId: "",
    overview: null,
    project: null,
    environments: [],
    counts: null,
    availableActions: [],
    inbox: null,
    inboxError: "",
    connection: "disconnected",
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
    connect: vi.fn(async () => {}),
    loginPassword: vi.fn(async () => ({ ok: true })),
    loginPairing: vi.fn(async () => ({ ok: true })),
    changePassword: vi.fn(async () => ({
      user_id: "user-linqing",
      password_updated_at: "2026-12-28T02:05:00Z",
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
    generation: null,
    clearError: vi.fn(),
    retry: vi.fn(async () => ({ ok: true })),
    writable: false,
    connectedLive: false,
    can: vi.fn(() => false),
    whyCannot: vi.fn(() => "需保持实时连接状态才能写入"),
    ...overrides,
  };
}

function renderPanel(hub: Hub) {
  return render(
    <UxModeProvider>
      <ConnectionPanel hub={hub} />
    </UxModeProvider>,
  );
}

describe("ConnectionPanel 登录与账号连接面板", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    localStorage.clear();
  });

  it("默认展示账号密码登录与配对码登录两个主标签，旧版凭据与令牌文件入口默认折叠", () => {
    const hub = createMockHub();
    const { container } = renderPanel(hub);

    const passwordTab = screen.getByRole("tab", { name: "账号密码登录" });
    const pairingTab = screen.getByRole("tab", { name: "配对码登录" });
    expect(passwordTab).toHaveAttribute("aria-selected", "true");
    expect(pairingTab).toHaveAttribute("aria-selected", "false");

    const legacySummary = screen.getByText("复用本机已保存凭据 / 导入旧版令牌文件");
    const detailsEl = legacySummary.closest("details");
    expect(detailsEl).not.toBeNull();
    expect(detailsEl).not.toHaveAttribute("open");
    expect(container.querySelector("details.ch-disclosure")?.hasAttribute("open")).toBe(false);

    // 用户名与密码为空时禁止提交
    expect(screen.getByRole("button", { name: "登录并连接 Hub" })).toBeDisabled();
  });

  it("填写 Hub 地址、用户名和密码提交后调用 hub.loginPassword 并传递规范化参数", async () => {
    const user = userEvent.setup();
    const loginPassword = vi.fn(async () => ({ ok: true }));
    const hub = createMockHub({ loginPassword });
    renderPanel(hub);

    const urlInput = screen.getByPlaceholderText("https://hub.example.com 或 http://127.0.0.1:19080");
    const usernameInput = screen.getByLabelText("用户名");
    const passwordInput = screen.getByLabelText("密码");

    await user.clear(urlInput);
    await user.type(urlInput, "https://hub.cloudhelm.local/");
    await user.type(usernameInput, "  linqing  ");
    await user.type(passwordInput, "StrongPass#2026");

    const submitBtn = screen.getByRole("button", { name: "登录并连接 Hub" });
    expect(submitBtn).toBeEnabled();
    await user.click(submitBtn);

    expect(loginPassword).toHaveBeenCalledTimes(1);
    expect(loginPassword).toHaveBeenCalledWith(
      "https://hub.cloudhelm.local",
      "linqing",
      "StrongPass#2026",
      false,
    );
    await waitFor(() => {
      expect(passwordInput).toHaveValue("");
    });
  });

  it("切换到配对码登录并输入 CH-ABCD-1234 提交时调用 hub.loginPairing", async () => {
    const user = userEvent.setup();
    const loginPairing = vi.fn(async () => ({ ok: true }));
    const hub = createMockHub({ loginPairing });
    renderPanel(hub);

    await user.click(screen.getByRole("tab", { name: "配对码登录" }));
    expect(screen.getByRole("tab", { name: "配对码登录" })).toHaveAttribute("aria-selected", "true");

    const pairingInput = screen.getByLabelText(/一次性配对码/);
    await user.type(pairingInput, "CH-ABCD-1234");
    await user.click(screen.getByRole("button", { name: "使用配对码登录" }));

    expect(loginPairing).toHaveBeenCalledTimes(1);
    expect(loginPairing).toHaveBeenCalledWith(
      "http://127.0.0.1:19080",
      "CH-ABCD-1234",
      true,
    );
    await waitFor(() => {
      expect(pairingInput).toHaveValue("");
    });
  });

  it("后端返回 invalid_credentials 与 account_temporarily_locked 中文错误时完整展示中文说明而非裸英文码", async () => {
    const user = userEvent.setup();
    const loginPassword = vi
      .fn<Hub["loginPassword"]>()
      .mockResolvedValueOnce({
        ok: false,
        error: new HubError("invalid_credentials", 401, [], {
          serverMessage: "用户名或密码不正确",
          hint: "请核对账号与密码后重试，注意区分大小写。",
        }),
      })
      .mockResolvedValueOnce({
        ok: false,
        error: new HubError("account_temporarily_locked", 429, [], {
          serverMessage: "连续登录失败次数过多，该账号已暂时锁定",
          hint: "请等待 15 分钟后再试，或联系管理员重置锁定状态。",
        }),
      });
    const hub = createMockHub({ loginPassword });
    renderPanel(hub);

    await user.type(screen.getByLabelText("用户名"), "linqing");
    await user.type(screen.getByLabelText("密码"), "WrongPass1");
    await user.click(screen.getByRole("button", { name: "登录并连接 Hub" }));

    expect(await screen.findByText("用户名或密码不正确")).toBeInTheDocument();
    expect(screen.getByText("请核对账号与密码后重试，注意区分大小写。")).toBeInTheDocument();
    expect(screen.queryByText(/invalid_credentials/)).not.toBeInTheDocument();

    // 再次提交触发临时锁定错误
    await user.click(screen.getByRole("button", { name: "登录并连接 Hub" }));

    expect(await screen.findByText("连续登录失败次数过多，该账号已暂时锁定")).toBeInTheDocument();
    expect(
      screen.getByText("请等待 15 分钟后再试，或联系管理员重置锁定状态。"),
    ).toBeInTheDocument();
    expect(screen.queryByText(/account_temporarily_locked/)).not.toBeInTheDocument();
  });

  it("已连接态展示用户信息与账号入口，支持生成一次性配对码、修改密码及退出登录", async () => {
    const user = userEvent.setup();
    const issued: PairingCodeResult = {
      pairing_id: "pair-001",
      pairing_code: "CH-8899-6655",
      user_id: "user-linqing",
      lifetime_seconds: 300,
      expires_at: "2026-12-28T02:05:00Z",
    };
    const postRead = vi.fn(async () => issued);
    const changePassword = vi.fn(async () => ({
      user_id: "user-linqing",
      password_updated_at: "2026-12-28T02:05:00Z",
    }));
    const disconnect = vi.fn(async () => {});

    const hub = createMockHub({
      identity: createSampleIdentity(),
      overview: createSampleOverview(),
      project: createSampleOverview().project,
      connection: "live",
      connectedLive: true,
      writable: true,
      generation: "gen-live-01",
      postRead: postRead as Hub["postRead"],
      changePassword,
      disconnect,
    });
    renderPanel(hub);

    // 验证用户信息与核心操作入口
    expect(screen.getByText("林清")).toBeInTheDocument();
    expect(screen.getByText("订单中心")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "生成一次性配对码" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "修改登录密码" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "安全退出登录" })).toBeEnabled();

    // 生成一次性配对码并展示返回短码
    await user.click(screen.getByRole("button", { name: "生成一次性配对码" }));
    expect(postRead).toHaveBeenCalledWith("/api/auth/pairing-codes", {});
    expect(await screen.findByText("CH-8899-6655")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "一键复制" })).toBeInTheDocument();

    // 打开修改密码弹窗并验证校验与提交
    await user.click(screen.getByRole("button", { name: "修改登录密码" }));
    await user.type(screen.getByLabelText("当前密码"), "OldPass!123");
    await user.type(screen.getByLabelText("新密码"), "NewPass!456");
    await user.type(screen.getByLabelText("确认新密码"), "Mismatch!789");
    await user.click(screen.getByRole("button", { name: "确认修改密码" }));

    expect(
      await screen.findByText(/两次输入的新密码不一致，请重新核对/),
    ).toBeInTheDocument();
    expect(changePassword).not.toHaveBeenCalled();

    const confirmInput = screen.getByLabelText("确认新密码");
    await user.clear(confirmInput);
    await user.type(confirmInput, "NewPass!456");
    await user.click(screen.getByRole("button", { name: "确认修改密码" }));

    expect(changePassword).toHaveBeenCalledWith("OldPass!123", "NewPass!456");
    expect(await screen.findByText("登录密码已更新。")).toBeInTheDocument();

    // 点击安全退出登录
    await user.click(screen.getByRole("button", { name: "安全退出登录" }));
    expect(disconnect).toHaveBeenCalledWith(false);
  });
});
