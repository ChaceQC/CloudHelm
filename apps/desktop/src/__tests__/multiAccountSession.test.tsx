import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TaskThreadSidebar } from "../components/workspace/TaskThreadSidebar";
import { useHub } from "../hub/useHub";
import { HubClock } from "../lib/hubTime";
import { explainError } from "../lib/status";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import { UxModeProvider } from "../lib/uxMode";
import { createTauriEventBus } from "../test/setup";
import type { Connected, Identity, SavedAccount } from "../types";
import type { Hub } from "../useHub";

const invokeMock = vi.fn();
const eventBus = createTauriEventBus();

vi.mock("@tauri-apps/api/core", () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
  isTauri: () => true,
}));

vi.mock("@tauri-apps/api/event", () => ({
  listen: <T,>(event: string, handler: (e: { event: string; payload: T }) => void) =>
    eventBus.listen<T>(event, handler),
}));

function makeIdentity(overrides: Partial<Identity> = {}): Identity {
  return {
    schema_revision: "identity-r1",
    user_id: "user-linqing",
    username: "linqing",
    display_name: "林清",
    session_id: "sess-01",
    expires_at: "2027-01-27T10:00:00Z",
    access_expires_at: "2026-12-28T02:30:00Z",
    ...overrides,
  };
}

function makeSavedAccount(overrides: Partial<SavedAccount> = {}): SavedAccount {
  return {
    account_id: "acct-linqing",
    base_url: "https://hub.example.com",
    dev_loopback: false,
    user_id: "user-linqing",
    username: "linqing",
    display_name: "林清",
    last_used_at: "2026-12-28T02:00:00Z",
    auto_login: false,
    has_saved_session: true,
    ...overrides,
  };
}

function makeConnected(overrides: Partial<Connected> = {}): Connected {
  return {
    identity: makeIdentity(),
    generation: "gen-1",
    base_url: "https://hub.example.com",
    account_id: "acct-linqing",
    saved: true,
    ...overrides,
  };
}

function createSidebarMockHub(overrides: Partial<Hub> = {}): Hub {
  return {
    identity: makeIdentity(),
    savedAccounts: [],
    currentHubUrl: "https://hub.example.com",
    currentAccountId: "acct-linqing",
    autoLoggingInAccount: null,
    projects: [],
    projectsNextCursor: null,
    loadingMoreProjects: false,
    loadMoreProjects: vi.fn(async () => {}),
    reloadProjects: vi.fn(async () => {}),
    selectedProjectId: "proj-1",
    overview: null,
    project: null,
    environments: [],
    counts: null,
    availableActions: ["resource.read", "task.command"],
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
      throw new Error("未配置 query");
    }),
    postRead: vi.fn(async () => {
      throw new Error("未配置 postRead");
    }),
    command: vi.fn(async () => ({ ok: true })),
    submitSecret: vi.fn(async () => {
      throw new Error("未配置 submitSecret");
    }),
    openPreview: vi.fn(async () => {}),
    closePreviews: vi.fn(),
    subscribeServiceLogs: vi.fn(async () => "sub-1"),
    unsubscribeServiceLogs: vi.fn(),
    unsubscribeStream: vi.fn(),
    generation: "gen-1",
    clearError: vi.fn(),
    retry: vi.fn(async () => ({ ok: true })),
    writable: true,
    connectedLive: true,
    can: vi.fn(() => true),
    whyCannot: vi.fn(() => undefined),
    ...overrides,
  };
}

describe("多账号会话生命周期、双 Token 事件与侧边栏快捷切号", () => {
  beforeEach(() => {
    invokeMock.mockReset();
    eventBus.clear();
  });

  it("新增 refresh/saved-session 错误码均返回自然中文提示", () => {
    const codes = [
      "refresh_token_invalid",
      "refresh_token_expired",
      "refresh_token_revoked",
      "refresh_token_reused",
      "saved_session_unavailable",
      "saved_account_not_found",
    ];
    for (const code of codes) {
      const notice = explainError(code);
      expect(notice.title).toMatch(/[\u4e00-\u9fff]/);
      expect(notice.title).not.toContain(code);
      expect(notice.hint).toBeTruthy();
    }
  });

  it("useHub 支持冷启动自动登录、hub-session-refreshed 更新与 hub-session-revoked 吊销回收", async () => {
    const autoAccount = makeSavedAccount({
      account_id: "acct-auto",
      auto_login: true,
      has_saved_session: true,
    });
    const refreshedAccounts = [
      makeSavedAccount({
        account_id: "acct-auto",
        auto_login: true,
        has_saved_session: false,
      }),
    ];
    let savedListCalls = 0;

    invokeMock.mockImplementation(async (cmd: string, args?: Record<string, unknown>) => {
      if (cmd === "hub_saved_accounts_list") {
        savedListCalls += 1;
        return savedListCalls >= 3 ? refreshedAccounts : [autoAccount];
      }
      if (cmd === "hub_transition") return "gen-auto-1";
      if (cmd === "hub_login_saved_account") {
        return makeConnected({
          generation: String(args?.generation ?? "gen-auto-1"),
          account_id: "acct-auto",
          base_url: "https://hub.example.com",
        });
      }
      if (cmd === "hub_pending") return [];
      if (cmd === "hub_request") {
        const req = args?.request as { route?: string } | undefined;
        if (req?.route === "/api/health/stack") {
          return { status: 200, body: { status: "healthy", warnings: [], database: { ready: true }, worker: { online: true, detail: "ok" }, resource_host: { configured: false, reachable: false }, remote_channel: { target_count: 0, online_target_count: 0, stale_target_count: 0 }, engineering_registered: true, hub_monitor_configured: true, checked_at: "2026-12-28T02:00:00Z" }, receipt: null };
        }
        return { status: 200, body: { items: [], next_cursor: null }, receipt: null };
      }
      return undefined;
    });

    const { result } = renderHook(() => useHub());

    await waitFor(() => {
      expect(result.current.identity?.user_id).toBe("user-linqing");
    });
    expect(result.current.currentHubUrl).toBe("https://hub.example.com");
    expect(result.current.currentAccountId).toBe("acct-auto");
    expect(result.current.autoLoggingInAccount).toBeNull();

    // 推送旧 generation 的刷新事件被忽略
    const staleIdentity = makeIdentity({ access_expires_at: "2099-01-01T00:00:00Z" });
    act(() => {
      eventBus.emit("hub-session-refreshed", { generation: "gen-stale", identity: staleIdentity });
    });
    expect(result.current.identity?.access_expires_at).toBe("2026-12-28T02:30:00Z");

    // 推送当前 generation 的刷新事件更新 identity
    const updatedIdentity = makeIdentity({ access_expires_at: "2026-12-28T03:00:00Z" });
    act(() => {
      eventBus.emit("hub-session-refreshed", { generation: "gen-auto-1", identity: updatedIdentity });
    });
    expect(result.current.identity?.access_expires_at).toBe("2026-12-28T03:00:00Z");

    // 推送当前 generation 的会话吊销事件清空登录态、设置错误并刷新已保存账号
    act(() => {
      eventBus.emit("hub-session-revoked", { generation: "gen-auto-1", code: "refresh_token_revoked" });
    });
    await waitFor(() => {
      expect(result.current.connection).toBe("revoked");
      expect(result.current.identity).toBeNull();
      expect(result.current.currentHubUrl).toBe("");
      expect(result.current.currentAccountId).toBeNull();
      expect(result.current.error).toBe("refresh_token_revoked");
      expect(result.current.savedAccounts[0]?.has_saved_session).toBe(false);
    });
  });

  it("switchToLoginPicker 只调用 hub_transition 而不调 hub_logout；disconnect 调用 hub_logout({ removeAccount })", async () => {
    const acc = makeSavedAccount({ auto_login: false });
    invokeMock.mockImplementation(async (cmd: string, args?: Record<string, unknown>) => {
      if (cmd === "hub_saved_accounts_list") return [acc];
      if (cmd === "hub_transition") return "gen-2";
      if (cmd === "hub_login_password") {
        return makeConnected({ generation: String(args?.generation ?? "gen-2") });
      }
      if (cmd === "hub_pending") return [];
      if (cmd === "hub_request") {
        return { status: 200, body: { items: [], next_cursor: null }, receipt: null };
      }
      if (cmd === "hub_logout") return "gen-3";
      return undefined;
    });

    const { result } = renderHook(() => useHub());
    await waitFor(() => {
      expect(result.current.savedAccounts).toHaveLength(1);
    });

    await act(async () => {
      await result.current.loginPassword("https://hub.example.com", "linqing", "Pass123!", false, {
        rememberAccount: true,
        autoLogin: false,
      });
    });
    expect(result.current.identity?.display_name).toBe("林清");

    // 切换账号回选号页：不能调 hub_logout
    invokeMock.mockClear();
    await act(async () => {
      await result.current.switchToLoginPicker();
    });
    expect(result.current.identity).toBeNull();
    expect(result.current.currentHubUrl).toBe("");
    expect(invokeMock).toHaveBeenCalledWith("hub_transition", { forget: false });
    expect(invokeMock).not.toHaveBeenCalledWith("hub_logout", expect.anything());

    // 退出并移除账号：调 hub_logout({ removeAccount: true })
    invokeMock.mockClear();
    await act(async () => {
      await result.current.disconnect(true);
    });
    expect(invokeMock).toHaveBeenCalledWith("hub_logout", { removeAccount: true });
  });

  it("TaskThreadSidebar 底部账号快捷菜单支持展示其他保存账号（最多 4 个）、一键切号、切页与退出登录", async () => {
    const user = userEvent.setup();
    const loginSavedAccount = vi.fn(async () => ({ ok: true }));
    const switchToLoginPicker = vi.fn(async () => {});
    const disconnect = vi.fn(async () => {});
    const onOpenConnection = vi.fn();
    const onQuickSwitchAccount = vi.fn();

    const savedAccounts: SavedAccount[] = [
      makeSavedAccount({ account_id: "acct-linqing", display_name: "林清" }),
      makeSavedAccount({ account_id: "acct-2", display_name: "周禾", base_url: "https://dev.example.com", has_saved_session: true }),
      makeSavedAccount({ account_id: "acct-3", display_name: "顾明", base_url: "https://qa.example.com", has_saved_session: false }),
      makeSavedAccount({ account_id: "acct-4", display_name: "沈川", base_url: "https://ops.example.com", has_saved_session: true }),
      makeSavedAccount({ account_id: "acct-5", display_name: "许宁", base_url: "https://lab.example.com", has_saved_session: true }),
      makeSavedAccount({ account_id: "acct-6", display_name: "第六号", base_url: "https://six.example.com", has_saved_session: true }),
    ];

    const hub = createSidebarMockHub({
      savedAccounts,
      currentAccountId: "acct-linqing",
      currentHubUrl: "https://hub.example.com",
      loginSavedAccount,
      switchToLoginPicker,
      disconnect,
    });

    render(
      <HubClock value={hub.now}>
        <UxModeProvider>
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
            onSelectPage={vi.fn()}
            onOpenConnection={onOpenConnection}
            onQuickSwitchAccount={onQuickSwitchAccount}
            onExpandAndSearch={vi.fn()}
            onCloseOverlay={vi.fn()}
          />
        </UxModeProvider>
      </HubClock>,
    );

    // 点击底部账号条展开菜单
    await user.click(screen.getByRole("button", { name: /林清/ }));
    const menu = screen.getByRole("menu", { name: "账号快捷菜单" });
    expect(menu).toBeInTheDocument();
    expect(screen.getByText("@linqing")).toBeInTheDocument();
    expect(screen.getByText("https://hub.example.com")).toBeInTheDocument();

    // 最多显示 4 个其他保存账号，不展示第六号
    expect(screen.getByRole("menuitem", { name: /周禾/ })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /顾明/ })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /沈川/ })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: /许宁/ })).toBeInTheDocument();
    expect(screen.queryByRole("menuitem", { name: /第六号/ })).not.toBeInTheDocument();

    // 点击失效账号“顾明”触发 onQuickSwitchAccount
    await user.click(screen.getByRole("menuitem", { name: /顾明/ }));
    expect(onQuickSwitchAccount).toHaveBeenCalledWith(savedAccounts[2]);

    // 再次展开测试底部动作项
    await user.click(screen.getByRole("button", { name: /林清/ }));
    await user.click(screen.getByRole("menuitem", { name: "连接与账号设置" }));
    expect(onOpenConnection).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: /林清/ }));
    await user.click(screen.getByRole("menuitem", { name: "切换其他账号" }));
    expect(switchToLoginPicker).toHaveBeenCalledTimes(1);

    await user.click(screen.getByRole("button", { name: /林清/ }));
    await user.click(screen.getByRole("menuitem", { name: "退出登录" }));
    expect(disconnect).toHaveBeenCalledWith(false);

    // Esc 关闭菜单
    await user.click(screen.getByRole("button", { name: /林清/ }));
    expect(screen.getByRole("menu", { name: "账号快捷菜单" })).toBeInTheDocument();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("menu", { name: "账号快捷菜单" })).not.toBeInTheDocument();
  });

  it("冷启动自动登录失败时清空加载态、展示错误且不会无限重试；折叠态侧边栏同样可打开账号菜单", async () => {
    const user = userEvent.setup();
    const autoAccount = makeSavedAccount({
      account_id: "acct-auto-fail",
      auto_login: true,
      has_saved_session: true,
    });
    let loginSavedCalls = 0;

    invokeMock.mockImplementation(async (cmd: string) => {
      if (cmd === "hub_saved_accounts_list") return [autoAccount];
      if (cmd === "hub_transition") return "gen-fail-1";
      if (cmd === "hub_login_saved_account") {
        loginSavedCalls += 1;
        throw JSON.stringify({ code: "refresh_token_expired", status: 401 });
      }
      return undefined;
    });

    const { result } = renderHook(() => useHub());
    await waitFor(() => {
      expect(result.current.autoLoggingInAccount).toBeNull();
      expect(result.current.error).toBe("refresh_token_expired");
    });
    expect(loginSavedCalls).toBe(1);

    // 折叠态侧边栏点击头像可展开账号菜单
    const loginSavedAccount = vi.fn(async () => ({ ok: true }));
    const hub = createSidebarMockHub({
      savedAccounts: [
        makeSavedAccount({ account_id: "acct-linqing", display_name: "林清" }),
        makeSavedAccount({ account_id: "acct-peer", display_name: "周禾", has_saved_session: true }),
      ],
      currentAccountId: "acct-linqing",
      loginSavedAccount,
    });

    render(
      <HubClock value={hub.now}>
        <UxModeProvider>
          <TaskThreadSidebar
            hub={hub}
            page="tasks"
            collapsed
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
            onSelectPage={vi.fn()}
            onOpenConnection={vi.fn()}
            onExpandAndSearch={vi.fn()}
            onCloseOverlay={vi.fn()}
          />
        </UxModeProvider>
      </HubClock>,
    );

    await user.click(screen.getByRole("button", { name: "连接与账号" }));
    expect(screen.getByRole("menu", { name: "账号快捷菜单" })).toBeInTheDocument();
    await user.click(screen.getByRole("menuitem", { name: /周禾/ }));
    expect(loginSavedAccount).toHaveBeenCalledWith("acct-peer");
  });
});
