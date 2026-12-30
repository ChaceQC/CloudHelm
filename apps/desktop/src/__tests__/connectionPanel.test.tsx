import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { HubError } from "../api";
import { ConnectionPanel } from "../ConnectionPanel";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import { UxModeProvider } from "../lib/uxMode";
import type { Identity, PairingCodeResult, ProjectOverview, SavedAccount } from "../types";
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
    username: "linqing",
    display_name: "林清",
    session_id: "sess-desktop-01",
    expires_at: "2027-01-27T10:00:00Z",
    access_expires_at: "2026-12-28T02:30:00Z",
  };
}

function createSavedAccount(overrides: Partial<SavedAccount> = {}): SavedAccount {
  return {
    account_id: "acct-linqing",
    base_url: "https://hub.cloudhelm.local",
    dev_loopback: false,
    user_id: "user-linqing",
    username: "linqing",
    display_name: "林清",
    last_used_at: "2026-12-28T01:30:00Z",
    auto_login: false,
    has_saved_session: true,
    ...overrides,
  };
}

function createMockHub(overrides: Partial<Hub> = {}): Hub {
  return {
    identity: null,
    savedAccounts: [],
    currentHubUrl: "",
    currentAccountId: null,
    autoLoggingInAccount: null,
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

describe("ConnectionPanel 多账号登录与账号连接面板", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    localStorage.clear();
  });

  it("无保存账号时展示首次登录表单，移除旧版令牌文件入口，默认勾选保存账号且可选自动登录", async () => {
    const user = userEvent.setup();
    const loginPassword = vi.fn(async () => ({ ok: true }));
    const hub = createMockHub({ loginPassword });
    renderPanel(hub);

    expect(screen.getByRole("tab", { name: "账号密码登录" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tab", { name: "配对码登录" })).toHaveAttribute("aria-selected", "false");
    expect(screen.queryByText(/导入旧版令牌文件/)).not.toBeInTheDocument();
    expect(screen.queryByText(/复用本机已保存凭据/)).not.toBeInTheDocument();

    const rememberBox = screen.getByLabelText("保存此账号，下次免密登录");
    const autoLoginBox = screen.getByLabelText("启动时自动登录");
    expect(rememberBox).toBeChecked();
    expect(autoLoginBox).not.toBeChecked();
    expect(autoLoginBox).toBeEnabled();

    // 取消勾选“保存此账号”后，自动登录被禁用并取消
    await user.click(autoLoginBox);
    expect(autoLoginBox).toBeChecked();
    await user.click(rememberBox);
    expect(rememberBox).not.toBeChecked();
    expect(autoLoginBox).not.toBeChecked();
    expect(autoLoginBox).toBeDisabled();

    // 重新勾选保存账号和自动登录并提交
    await user.click(rememberBox);
    await user.click(autoLoginBox);

    const urlInput = screen.getByPlaceholderText("https://hub.example.com 或 http://127.0.0.1:19080");
    await user.clear(urlInput);
    await user.type(urlInput, "https://hub.cloudhelm.local/");
    await user.type(screen.getByLabelText("用户名"), "  linqing  ");
    await user.type(screen.getByLabelText("密码"), "StrongPass#2026");

    await user.click(screen.getByRole("button", { name: "登录并连接 Hub" }));

    expect(loginPassword).toHaveBeenCalledTimes(1);
    expect(loginPassword).toHaveBeenCalledWith(
      "https://hub.cloudhelm.local",
      "linqing",
      "StrongPass#2026",
      false,
      { rememberAccount: true, autoLogin: true },
    );
    await waitFor(() => {
      expect(screen.getByLabelText("密码")).toHaveValue("");
    });
  });

  it("切换到配对码登录提交时调用 hub.loginPairing 并传递保存与自动登录选项", async () => {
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
      { rememberAccount: true, autoLogin: false },
    );
    await waitFor(() => {
      expect(pairingInput).toHaveValue("");
    });
  });

  it("后端返回中文业务错误时完整展示中文说明而非裸英文码", async () => {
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

    await user.click(screen.getByRole("button", { name: "登录并连接 Hub" }));

    expect(await screen.findByText("连续登录失败次数过多，该账号已暂时锁定")).toBeInTheDocument();
    expect(screen.queryByText(/account_temporarily_locked/)).not.toBeInTheDocument();
  });

  it("冷启动自动登录加载态展示头像、账号与取消按钮，点击取消调用 hub.cancelAutoLogin", async () => {
    const user = userEvent.setup();
    const cancelAutoLogin = vi.fn(async () => {});
    const autoAccount = createSavedAccount({ auto_login: true });
    const hub = createMockHub({
      savedAccounts: [autoAccount],
      autoLoggingInAccount: autoAccount,
      connection: "connecting",
      cancelAutoLogin,
    });
    renderPanel(hub);

    expect(screen.getByText("林清")).toBeInTheDocument();
    expect(screen.getByText("@linqing")).toBeInTheDocument();
    expect(screen.getByText("https://hub.cloudhelm.local")).toBeInTheDocument();
    expect(screen.getByText("正在登录…")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "取消" }));
    expect(cancelAutoLogin).toHaveBeenCalledTimes(1);
  });

  it("有多个保存账号时默认展示 QQ 风格选号卡，支持切换账号、自动登录开关与一键免密登录", async () => {
    const user = userEvent.setup();
    const acc1 = createSavedAccount({
      account_id: "acct-1",
      display_name: "林清",
      username: "linqing",
      base_url: "https://hub-prod.example.com",
      auto_login: false,
      has_saved_session: true,
    });
    const acc2 = createSavedAccount({
      account_id: "acct-2",
      user_id: "user-zhouhe",
      display_name: "周禾",
      username: "zhouhe",
      base_url: "http://127.0.0.1:19080",
      dev_loopback: true,
      auto_login: true,
      has_saved_session: true,
    });
    const loginSavedAccount = vi.fn(async () => ({ ok: true }));
    const setAccountAutoLogin = vi.fn(async () => {});
    const hub = createMockHub({
      savedAccounts: [acc1, acc2],
      loginSavedAccount,
      setAccountAutoLogin,
    });
    renderPanel(hub);

    // 默认选中第一个主账号
    expect(screen.getByRole("heading", { name: "林清" })).toBeInTheDocument();
    expect(screen.getByText("@linqing")).toBeInTheDocument();
    expect(screen.getByText("https://hub-prod.example.com")).toBeInTheDocument();

    // 切换自动登录复选框
    await user.click(screen.getByLabelText("启动时自动登录"));
    expect(setAccountAutoLogin).toHaveBeenCalledWith("acct-1", true);

    // 在下方切号条切换到第二个账号
    const switcher = screen.getByRole("listbox", { name: "已保存账号列表" });
    await user.click(within(switcher).getByRole("option", { name: /周禾/ }));

    expect(screen.getByRole("heading", { name: "周禾" })).toBeInTheDocument();
    expect(screen.getByText("@zhouhe")).toBeInTheDocument();
    expect(screen.getByText("http://127.0.0.1:19080")).toBeInTheDocument();

    // 一键免密登录
    await user.click(screen.getByRole("button", { name: "登录" }));
    expect(loginSavedAccount).toHaveBeenCalledWith("acct-2");

    // 点击“使用其他账号登录”可进入表单并返回
    await user.click(screen.getByRole("button", { name: "使用其他账号登录" }));
    expect(screen.getByRole("tab", { name: "账号密码登录" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "← 返回已保存账号" }));
    expect(screen.getByRole("heading", { name: "周禾" })).toBeInTheDocument();
  });

  it("已失效保存账号点击「重新验证登录」或免密登录收到 401 refresh 失效时自动回填 Hub 地址与用户名到密码表单", async () => {
    const user = userEvent.setup();
    const expiredAcc = createSavedAccount({
      account_id: "acct-expired",
      display_name: "周禾",
      username: "zhouhe",
      base_url: "https://hub-staging.example.com",
      has_saved_session: false,
      auto_login: false,
    });
    const activeAcc = createSavedAccount({
      account_id: "acct-active",
      display_name: "林清",
      username: "linqing",
      base_url: "https://hub-prod.example.com",
      has_saved_session: true,
    });
    const loginSavedAccount = vi.fn<Hub["loginSavedAccount"]>(async () => ({
      ok: false,
      error: new HubError("refresh_token_expired", 401),
    }));
    const hub = createMockHub({
      savedAccounts: [expiredAcc, activeAcc],
      loginSavedAccount,
    });
    renderPanel(hub);

    // 场景 1：has_saved_session=false 直接提示失效并禁用自动登录
    expect(screen.getByText("登录已失效，需重新输入密码")).toBeInTheDocument();
    expect(screen.getByLabelText("启动时自动登录")).toBeDisabled();

    await user.click(screen.getByRole("button", { name: "重新验证登录" }));
    expect(screen.getByPlaceholderText("https://hub.example.com 或 http://127.0.0.1:19080")).toHaveValue(
      "https://hub-staging.example.com",
    );
    expect(screen.getByLabelText("用户名")).toHaveValue("zhouhe");
    await waitFor(() => {
      expect(screen.getByLabelText("密码")).toHaveFocus();
    });

    // 场景 2：返回已保存账号，切换至 activeAcc，点击登录遇到 refresh_token_expired 自动跳密码表单并回填
    await user.click(screen.getByRole("button", { name: "← 返回已保存账号" }));
    const switcher = screen.getByRole("listbox", { name: "已保存账号列表" });
    await user.click(within(switcher).getByRole("option", { name: /林清/ }));
    await user.click(screen.getByRole("button", { name: "登录" }));

    expect(loginSavedAccount).toHaveBeenCalledWith("acct-active");
    expect(await screen.findByText("登录已过期")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("https://hub.example.com 或 http://127.0.0.1:19080")).toHaveValue(
      "https://hub-prod.example.com",
    );
    expect(screen.getByLabelText("用户名")).toHaveValue("linqing");
  });

  it("点击「移除此账号」并确认后调用 hub.removeSavedAccount", async () => {
    const user = userEvent.setup();
    const removeSavedAccount = vi.fn(async () => {});
    const acc = createSavedAccount({ account_id: "acct-remove-1" });
    const hub = createMockHub({
      savedAccounts: [acc],
      removeSavedAccount,
    });
    renderPanel(hub);

    await user.click(screen.getByRole("button", { name: "移除此账号" }));
    expect(screen.getByText("移除此本机账号？")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "确认移除" }));
    expect(removeSavedAccount).toHaveBeenCalledWith("acct-remove-1", {
      revokeRemote: true,
      purgeCache: true,
    });
  });

  it("已连接态展示当前 Hub、技术详情，支持切号弹窗、生成配对码、修改密码、退出登录与退出并移除", async () => {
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
    const loginSavedAccount = vi.fn(async () => ({ ok: true }));
    const switchToLoginPicker = vi.fn(async () => {});

    const currentAcc = createSavedAccount({
      account_id: "acct-linqing",
      display_name: "林清",
      username: "linqing",
      base_url: "https://hub-live.example.com",
    });
    const peerAcc = createSavedAccount({
      account_id: "acct-zhouhe",
      user_id: "user-zhouhe",
      display_name: "周禾",
      username: "zhouhe",
      base_url: "https://hub-dev.example.com",
      has_saved_session: true,
    });

    const hub = createMockHub({
      identity: createSampleIdentity(),
      currentHubUrl: "https://hub-live.example.com",
      currentAccountId: "acct-linqing",
      savedAccounts: [currentAcc, peerAcc],
      overview: createSampleOverview(),
      project: createSampleOverview().project,
      connection: "live",
      connectedLive: true,
      writable: true,
      generation: "gen-live-01",
      postRead: postRead as Hub["postRead"],
      changePassword,
      disconnect,
      loginSavedAccount,
      switchToLoginPicker,
    });
    renderPanel(hub);

    // 验证 Hub 地址与用户信息
    expect(screen.getByText("https://hub-live.example.com")).toBeInTheDocument();
    expect(screen.getByText("林清")).toBeInTheDocument();
    expect(screen.getByText("@linqing")).toBeInTheDocument();
    expect(screen.getByText("订单中心")).toBeInTheDocument();
    expect(screen.getByText("linqing")).toBeInTheDocument();

    // 生成一次性配对码
    await user.click(screen.getByRole("button", { name: "生成一次性配对码" }));
    expect(postRead).toHaveBeenCalledWith("/api/auth/pairing-codes", {});
    expect(await screen.findByText("CH-8899-6655")).toBeInTheDocument();

    // 修改密码弹窗校验与提交
    await user.click(screen.getByRole("button", { name: "修改登录密码" }));
    await user.type(screen.getByLabelText("当前密码"), "OldPass!123");
    await user.type(screen.getByLabelText("新密码"), "NewPass!456");
    await user.type(screen.getByLabelText("确认新密码"), "Mismatch!789");
    await user.click(screen.getByRole("button", { name: "确认修改密码" }));
    expect(await screen.findByText(/两次输入的新密码不一致，请重新核对/)).toBeInTheDocument();
    expect(changePassword).not.toHaveBeenCalled();

    const confirmInput = screen.getByLabelText("确认新密码");
    await user.clear(confirmInput);
    await user.type(confirmInput, "NewPass!456");
    await user.click(screen.getByRole("button", { name: "确认修改密码" }));
    expect(changePassword).toHaveBeenCalledWith("OldPass!123", "NewPass!456");
    expect(await screen.findByText("登录密码已更新。")).toBeInTheDocument();

    // 切号弹窗：展示其他已保存账号支持一键切换及返回登录选号页
    await user.click(screen.getByRole("button", { name: "切换账号" }));
    const switchDialog = screen.getByRole("dialog", { name: "切换账号" });
    expect(within(switchDialog).getByText("周禾")).toBeInTheDocument();
    await user.click(within(switchDialog).getByRole("button", { name: "一键切换" }));
    expect(loginSavedAccount).toHaveBeenCalledWith("acct-zhouhe");

    // 再次打开切号弹窗测试“返回登录选号页”
    await user.click(screen.getByRole("button", { name: "切换账号" }));
    await user.click(screen.getByRole("button", { name: "返回登录选号页" }));
    expect(switchToLoginPicker).toHaveBeenCalledTimes(1);

    // 退出登录（保留账号外壳）
    await user.click(screen.getByRole("button", { name: "退出登录" }));
    expect(disconnect).toHaveBeenCalledWith(false);

    // 退出并移除本机账号（二次确认）
    await user.click(screen.getByRole("button", { name: "退出并移除本机账号" }));
    expect(screen.getByText("退出并移除本机账号？")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "确认退出并移除" }));
    expect(disconnect).toHaveBeenCalledWith(true);
  });
});
