import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { HubError } from "../api";
import { ErrorNotice } from "../components/Primitives";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import {
  usePaginatedQuery,
  type PaginatedResponse,
  type QueryParamValue,
} from "../lib/usePaginatedQuery";
import type { Hub } from "../useHub";

interface DemoItem {
  id: string;
  title: string;
  version: number;
}

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function createMockHub(queryImpl: Hub["query"], overrides: Partial<Hub> = {}): Hub {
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
    selectedProjectId: "proj-demo",
    overview: null,
    project: null,
    environments: [],
    counts: null,
    availableActions: [],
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
      user_id: "user-demo",
      password_updated_at: "2026-12-28T02:00:00Z",
    })),
    disconnect: vi.fn(async () => {}),
    selectProject: vi.fn(),
    refresh: vi.fn(async () => {}),
    refreshInbox: vi.fn(async () => {}),
    query: queryImpl,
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
    writable: true,
    connectedLive: true,
    can: vi.fn(() => true),
    whyCannot: vi.fn(() => undefined),
    ...overrides,
  };
}

function PaginatedListHarness({
  hub,
  path,
  params,
  limit = 2,
  enabled = true,
  refreshKey = 0,
  deletedIds,
}: {
  hub: Hub;
  path: string;
  params?: Record<string, QueryParamValue>;
  limit?: number;
  enabled?: boolean;
  refreshKey?: number | string;
  deletedIds?: ReadonlySet<string>;
}) {
  const result = usePaginatedQuery<DemoItem>({
    hub,
    path,
    params,
    limit,
    enabled,
    refreshKey,
    getId: item => item.id,
    getVersion: item => item.version,
    deletedIds,
  });

  return (
    <section aria-label="分页列表测试容器">
      <div data-testid="loading">{result.loading ? "加载中" : "已就绪"}</div>
      <div data-testid="loading-more">{result.loadingMore ? "追加加载中" : "未追加"}</div>
      <div data-testid="next-cursor">{result.nextCursor ?? "无下一页"}</div>
      <div data-testid="total-count">{result.totalCount ?? "未知"}</div>
      <div data-testid="raw-error">{result.error}</div>
      {result.error && <ErrorNotice code={result.error} prefix="加载分页列表失败" />}

      <ul aria-label="条目列表">
        {result.items.map(item => (
          <li key={item.id} data-testid={`item-${item.id}`}>
            {item.title} (v{item.version})
          </li>
        ))}
      </ul>

      <button
        type="button"
        disabled={!result.nextCursor || result.loadingMore}
        onClick={() => {
          void result.loadMore();
        }}
      >
        加载更多
      </button>
      <button type="button" onClick={result.refresh}>
        手动刷新
      </button>
    </section>
  );
}

describe("usePaginatedQuery 分页列表查询 Hook", () => {
  it("首次加载分页数据并渲染条目列表、总条数与下一页游标", async () => {
    const queryMock = vi.fn(
      async (_route: string, _isCurrent?: () => boolean): Promise<PaginatedResponse<DemoItem>> => ({
        items: [
          { id: "task-101", title: "补齐登录审计日志", version: 1 },
          { id: "task-102", title: "优化构建缓存策略", version: 2 },
        ],
        next_cursor: "cursor-page-2",
        total_count: 5,
      }),
    );
    const hub = createMockHub(queryMock as unknown as Hub["query"]);

    render(<PaginatedListHarness hub={hub} path="/api/projects/proj-demo/tasks" limit={2} />);

    await waitFor(() => {
      expect(screen.getByTestId("loading")).toHaveTextContent("已就绪");
    });

    expect(queryMock).toHaveBeenCalledTimes(1);
    expect(queryMock.mock.calls[0][0]).toBe("/api/projects/proj-demo/tasks?limit=2");
    expect(screen.getByTestId("item-task-101")).toHaveTextContent("补齐登录审计日志 (v1)");
    expect(screen.getByTestId("item-task-102")).toHaveTextContent("优化构建缓存策略 (v2)");
    expect(screen.getByTestId("next-cursor")).toHaveTextContent("cursor-page-2");
    expect(screen.getByTestId("total-count")).toHaveTextContent("5");
    expect(screen.getByRole("button", { name: "加载更多" })).toBeEnabled();
  });

  it("调用 loadMore 追加下一页并按标识去重，且按版本号阻止旧版本覆盖新版本", async () => {
    const user = userEvent.setup();
    const queryMock = vi
      .fn<(route: string, isCurrent?: () => boolean) => Promise<PaginatedResponse<DemoItem>>>()
      .mockResolvedValueOnce({
        items: [
          { id: "task-101", title: "需求一（较新版本）", version: 3 },
          { id: "task-102", title: "需求二（初始版本）", version: 1 },
        ],
        next_cursor: "cursor-next",
        total_count: 3,
      })
      .mockResolvedValueOnce({
        items: [
          // 同 ID 但版本落后，必须被拒绝覆盖
          { id: "task-101", title: "需求一（过期旧版）", version: 2 },
          // 同 ID 且版本更新，应原地更新而不重复插入
          { id: "task-102", title: "需求二（更新版本）", version: 2 },
          // 新条目，应追加至尾部
          { id: "task-103", title: "需求三（新增条目）", version: 1 },
        ],
        next_cursor: null,
        total_count: 3,
      });
    const hub = createMockHub(queryMock as unknown as Hub["query"]);

    render(<PaginatedListHarness hub={hub} path="/api/projects/proj-demo/tasks" limit={2} />);

    await screen.findByTestId("item-task-101");
    await user.click(screen.getByRole("button", { name: "加载更多" }));

    await screen.findByTestId("item-task-103");

    expect(queryMock).toHaveBeenCalledTimes(2);
    expect(queryMock.mock.calls[1][0]).toBe(
      "/api/projects/proj-demo/tasks?limit=2&after=cursor-next",
    );

    const renderedItems = screen.getAllByRole("listitem");
    expect(renderedItems).toHaveLength(3);
    expect(screen.getByTestId("item-task-101")).toHaveTextContent("需求一（较新版本） (v3)");
    expect(screen.getByTestId("item-task-102")).toHaveTextContent("需求二（更新版本） (v2)");
    expect(screen.getByTestId("item-task-103")).toHaveTextContent("需求三（新增条目） (v1)");
    expect(screen.getByTestId("next-cursor")).toHaveTextContent("无下一页");
    expect(screen.getByRole("button", { name: "加载更多" })).toBeDisabled();
  });

  it("传入 deletedIds 后立即过滤已删除条目并扣减总数，且后续翻页同样过滤", async () => {
    const user = userEvent.setup();
    const queryMock = vi
      .fn<(route: string, isCurrent?: () => boolean) => Promise<PaginatedResponse<DemoItem>>>()
      .mockResolvedValueOnce({
        items: [
          { id: "task-201", title: "保留条目一", version: 1 },
          { id: "task-202", title: "即将删除条目", version: 1 },
        ],
        next_cursor: "cursor-after-del",
        total_count: 3,
      })
      .mockResolvedValueOnce({
        items: [
          // 模拟服务端尚未追平时仍带回已删除条目
          { id: "task-202", title: "即将删除条目", version: 1 },
          { id: "task-203", title: "保留条目三", version: 1 },
        ],
        next_cursor: null,
        total_count: 2,
      });
    const hub = createMockHub(queryMock as unknown as Hub["query"]);

    const { rerender } = render(
      <PaginatedListHarness
        hub={hub}
        path="/api/projects/proj-demo/tasks"
        limit={2}
        deletedIds={new Set<string>()}
      />,
    );

    await screen.findByTestId("item-task-202");
    expect(screen.getByTestId("total-count")).toHaveTextContent("3");

    const deletedSet = new Set(["task-202"]);
    rerender(
      <PaginatedListHarness
        hub={hub}
        path="/api/projects/proj-demo/tasks"
        limit={2}
        deletedIds={deletedSet}
      />,
    );

    expect(screen.queryByTestId("item-task-202")).not.toBeInTheDocument();
    expect(screen.getByTestId("item-task-201")).toBeInTheDocument();
    expect(screen.getByTestId("total-count")).toHaveTextContent("2");

    await user.click(screen.getByRole("button", { name: "加载更多" }));
    await screen.findByTestId("item-task-203");
    expect(screen.queryByTestId("item-task-202")).not.toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
  });

  it("筛选参数与接口路径变更时重置旧列表并丢弃过期在途响应", async () => {
    const firstReq = createDeferred<PaginatedResponse<DemoItem>>();
    const secondReq = createDeferred<PaginatedResponse<DemoItem>>();
    const thirdReq = createDeferred<PaginatedResponse<DemoItem>>();

    const queryMock = vi.fn(async (route: string) => {
      if (route.includes("state=active")) return firstReq.promise;
      if (route.includes("state=completed")) return secondReq.promise;
      if (route.startsWith("/api/projects/proj-demo/deliveries")) return thirdReq.promise;
      throw new Error(`未预期请求路径: ${route}`);
    });
    const hub = createMockHub(queryMock as Hub["query"]);

    const { rerender } = render(
      <PaginatedListHarness
        hub={hub}
        path="/api/projects/proj-demo/tasks"
        params={{ state: "active" }}
        limit={10}
      />,
    );

    expect(queryMock).toHaveBeenCalledWith(
      "/api/projects/proj-demo/tasks?state=active&limit=10",
      expect.any(Function),
    );

    // 旧请求仍在途中，切换筛选参数为 completed
    rerender(
      <PaginatedListHarness
        hub={hub}
        path="/api/projects/proj-demo/tasks"
        params={{ state: "completed" }}
        limit={10}
      />,
    );

    secondReq.resolve({
      items: [{ id: "task-done-1", title: "已完成任务", version: 1 }],
      next_cursor: null,
      total_count: 1,
    });
    await screen.findByTestId("item-task-done-1");

    // 迟到的旧请求返回，必须被丢弃
    firstReq.resolve({
      items: [{ id: "task-stale-1", title: "过期进行中任务", version: 1 }],
      next_cursor: "stale-cursor",
      total_count: 99,
    });

    await waitFor(() => {
      expect(screen.getByTestId("item-task-done-1")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("item-task-stale-1")).not.toBeInTheDocument();
    expect(screen.getByTestId("next-cursor")).toHaveTextContent("无下一页");

    // 切换 path 时立即清空旧数据并加载新路径
    rerender(
      <PaginatedListHarness
        hub={hub}
        path="/api/projects/proj-demo/deliveries"
        params={{}}
        limit={10}
      />,
    );

    expect(screen.queryByTestId("item-task-done-1")).not.toBeInTheDocument();

    thirdReq.resolve({
      items: [{ id: "deliv-1", title: "交付记录一", version: 1 }],
      next_cursor: null,
      total_count: 1,
    });
    await screen.findByTestId("item-deliv-1");
    expect(screen.getByTestId("item-deliv-1")).toHaveTextContent("交付记录一 (v1)");
  });

  it("请求失败时暴露错误并展示中文提示，且忽略会话切换异常", async () => {
    const user = userEvent.setup();
    const queryMock = vi
      .fn<(route: string, isCurrent?: () => boolean) => Promise<PaginatedResponse<DemoItem>>>()
      .mockRejectedValueOnce(new HubError("hub_unavailable"))
      .mockResolvedValueOnce({
        items: [{ id: "task-301", title: "恢复后条目", version: 1 }],
        next_cursor: "cursor-page-2",
        total_count: 2,
      })
      .mockRejectedValueOnce(new Error("拉取下一页任务列表超时，请稍后重试"));
    const hub = createMockHub(queryMock as unknown as Hub["query"]);

    render(<PaginatedListHarness hub={hub} path="/api/projects/proj-demo/tasks" limit={1} />);

    // 首次请求失败：展示清晰中文错误，而不是仅输出裸英文码
    const alertBox = await screen.findByRole("alert");
    expect(alertBox).toHaveTextContent("加载分页列表失败");
    expect(alertBox).toHaveTextContent("无法连接到 Hub 服务");
    expect(alertBox).toHaveTextContent("请确认 Hub 服务已启动");

    // 手动刷新恢复正常加载
    await user.click(screen.getByRole("button", { name: "手动刷新" }));
    await screen.findByTestId("item-task-301");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    // 翻页失败：保留现有条目并展示中文错误说明
    await user.click(screen.getByRole("button", { name: "加载更多" }));
    const nextAlert = await screen.findByRole("alert");
    expect(nextAlert).toHaveTextContent("拉取下一页任务列表超时，请稍后重试");
    expect(screen.getByTestId("item-task-301")).toBeInTheDocument();
  });
});
