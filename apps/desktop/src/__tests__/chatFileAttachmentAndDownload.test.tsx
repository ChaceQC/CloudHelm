import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import type {
  DownloadFileOptions,
  DownloadFileReply,
  FileTransferProgress,
  PickAndUploadOptions,
  PickAndUploadReply,
  UploadInlineFilesOptions,
  UploadInlineFilesReply,
} from "../api";
import { HubError } from "../api";
import {
  AgentComposer,
  bytesToBase64,
  composeMessageWithUploads,
  normalizeInlineUploadFilename,
  type TaskVersionTriple,
} from "../components/agent-conversation/AgentComposer";
import { AgentThreadFeed } from "../components/agent-conversation/AgentThreadFeed";
import { buildInitialThreadState } from "../components/agent-conversation/sessionStreamReducer";
import {
  MarkdownView,
  parseMarkdownFileLink,
  type MarkdownFileContext,
} from "../components/MarkdownView";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import type { Hub } from "../useHub";

const downloadFileMock = vi.fn<(options: DownloadFileOptions) => Promise<DownloadFileReply>>();
const pickAndUploadFilesMock = vi.fn<(options: PickAndUploadOptions) => Promise<PickAndUploadReply>>();
const uploadInlineFilesMock = vi.fn<(options: UploadInlineFilesOptions) => Promise<UploadInlineFilesReply>>();
let progressListener: ((event: FileTransferProgress) => void) | null = null;
const unlistenMock = vi.fn();

vi.mock("../api", async importOriginal => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    downloadFile: (options: DownloadFileOptions) => downloadFileMock(options),
    pickAndUploadFiles: (options: PickAndUploadOptions) => pickAndUploadFilesMock(options),
    uploadInlineFiles: (options: UploadInlineFilesOptions) => uploadInlineFilesMock(options),
    listenFileTransferProgress: vi.fn(async (handler: (event: FileTransferProgress) => void) => {
      progressListener = handler;
      return unlistenMock;
    }),
  };
});

const VERSION_TRIPLE: TaskVersionTriple = {
  version: 9,
  control_revision: 4,
  input_validity_revision: 2,
};

function createMockHub(overrides: Partial<Hub> = {}): Hub {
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
    availableActions: ["resource.read", "task.command", "workspace.write"],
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
    writable: true,
    connectedLive: true,
    can: vi.fn(() => true),
    whyCannot: vi.fn(() => undefined),
    ...overrides,
  };
}

describe("parseMarkdownFileLink 纯函数解析与安全校验", () => {
  const fullContext: MarkdownFileContext = {
    projectId: "proj-1",
    sourceId: "repo-1",
    workspaceId: "ws-1",
    generation: "gen-main",
  };

  it("正确解析工作区单文件、工作区目录打包、仓库单文件与仓库目录打包链接", () => {
    const wsFile = parseMarkdownFileLink("cloudhelm-file://workspace/reports/out.csv", fullContext);
    expect(wsFile).toEqual({
      kind: "workspace-file",
      path: "reports/out.csv",
      isArchive: false,
      suggestedFilename: "out.csv",
      route: "/api/workspaces/ws-1/raw?path=reports%2Fout.csv&download=1",
      missingContextReason: undefined,
      explicitScheme: true,
    });

    const wsDir = parseMarkdownFileLink("cloudhelm-file://workspace-archive/dist/assets/", fullContext);
    expect(wsDir).toEqual({
      kind: "workspace-archive",
      path: "dist/assets",
      isArchive: true,
      suggestedFilename: "assets.zip",
      route: "/api/workspaces/ws-1/archive?path=dist%2Fassets&format=zip",
      missingContextReason: undefined,
      explicitScheme: true,
    });

    const wsRootArchive = parseMarkdownFileLink("cloudhelm-file://workspace-archive/", fullContext);
    expect(wsRootArchive).toMatchObject({
      kind: "workspace-archive",
      path: "",
      isArchive: true,
      suggestedFilename: "workspace.zip",
      route: "/api/workspaces/ws-1/archive?format=zip",
    });

    const repoFile = parseMarkdownFileLink("cloudhelm-file://repo/docs/guide.md", fullContext);
    expect(repoFile).toEqual({
      kind: "repo-file",
      path: "docs/guide.md",
      isArchive: false,
      suggestedFilename: "guide.md",
      route: "/api/projects/proj-1/repositories/repo-1/raw?path=docs%2Fguide.md&download=1",
      missingContextReason: undefined,
      explicitScheme: true,
    });

    const repoArchive = parseMarkdownFileLink("cloudhelm-file://repo-archive/packages/app", fullContext);
    expect(repoArchive).toEqual({
      kind: "repo-archive",
      path: "packages/app",
      isArchive: true,
      suggestedFilename: "app.zip",
      route: "/api/projects/proj-1/repositories/repo-1/archive?path=packages%2Fapp&format=zip",
      missingContextReason: undefined,
      explicitScheme: true,
    });
  });

  it("智能兼容普通相对路径链接：优先工作区、无工作区回退仓库，无上下文时不转换", () => {
    const relWs = parseMarkdownFileLink("./dist/app.zip", fullContext);
    expect(relWs).toMatchObject({
      kind: "workspace-file",
      path: "dist/app.zip",
      suggestedFilename: "app.zip",
      route: "/api/workspaces/ws-1/raw?path=dist%2Fapp.zip&download=1",
      explicitScheme: false,
    });

    const relRepo = parseMarkdownFileLink("README.md", { projectId: "proj-1", sourceId: "repo-1" });
    expect(relRepo).toMatchObject({
      kind: "repo-file",
      path: "README.md",
      suggestedFilename: "README.md",
      route: "/api/projects/proj-1/repositories/repo-1/raw?path=README.md&download=1",
      explicitScheme: false,
    });

    expect(parseMarkdownFileLink("reports/out.csv", undefined)).toBeNull();
  });

  it("严格拦截危险协议、路径穿越、反斜杠、控制字符、.git 与超长路径", () => {
    const blockedCases = [
      "javascript:alert(1)",
      "data:text/html,<script>alert(1)</script>",
      "file:///etc/passwd",
      "mailto:test@example.com",
      "#section-1",
      "https://cloudhelm.dev/report.pdf",
      "/etc/passwd",
      "cloudhelm-file://workspace/",
      "cloudhelm-file://workspace/../secret.txt",
      "cloudhelm-file://workspace/%2e%2e/secret.txt",
      "cloudhelm-file://workspace/a\\b.txt",
      "cloudhelm-file://workspace/a%5cb.txt",
      "cloudhelm-file://workspace/.git/config",
      "cloudhelm-file://workspace/sub/.GIT/HEAD",
      "cloudhelm-file://workspace/bad\u0000name.txt",
      `cloudhelm-file://workspace/${"a".repeat(1025)}.txt`,
      "../outside.txt",
      ".git/config",
    ];
    for (const href of blockedCases) {
      expect(parseMarkdownFileLink(href, fullContext), `应拦截或忽略: ${href}`).toBeNull();
    }
  });

  it("缺少上下文时，显式 cloudhelm-file 链接返回 route=null 及提示文案", () => {
    const missing = parseMarkdownFileLink("cloudhelm-file://workspace/uploads/spec.pdf", undefined);
    expect(missing).toMatchObject({
      kind: "workspace-file",
      path: "uploads/spec.pdf",
      route: null,
      missingContextReason: "当前视图未关联工作区或仓库",
    });
  });
});

describe("MarkdownView 美化下载链接与 AgentThreadFeed 上下文透传", () => {
  let windowOpenSpy: MockInstance;

  beforeEach(() => {
    downloadFileMock.mockReset();
    pickAndUploadFilesMock.mockReset();
    unlistenMock.mockReset();
    progressListener = null;
    windowOpenSpy = vi.spyOn(window, "open").mockImplementation(() => null);
  });

  afterEach(() => {
    windowOpenSpy.mockRestore();
    vi.useRealTimers();
  });

  it("点击美化文件链接调用 downloadFile，展示下载中与已保存反馈并在 3 秒后复原", async () => {
    let resolveDownload!: (reply: DownloadFileReply) => void;
    downloadFileMock.mockImplementationOnce(
      () => new Promise<DownloadFileReply>(resolve => { resolveDownload = resolve; }),
    );

    const fileContext: MarkdownFileContext = {
      workspaceId: "ws-42",
      projectId: "proj-7",
      sourceId: "repo-3",
      generation: "gen-main",
    };

    render(
      <MarkdownView
        content="分析结果已生成，请下载 [月度报表.csv](cloudhelm-file://workspace/reports/monthly.csv) 查看。"
        fileContext={fileContext}
      />,
    );

    const downloadBtn = screen.getByRole("button", { name: /月度报表\.csv/ });
    expect(downloadBtn).toHaveClass("ch-md-file-link");
    expect(downloadBtn).not.toHaveClass("is-disabled");

    fireEvent.click(downloadBtn);

    expect(downloadFileMock).toHaveBeenCalledTimes(1);
    expect(downloadFileMock).toHaveBeenCalledWith({
      generation: "gen-main",
      route: "/api/workspaces/ws-42/raw?path=reports%2Fmonthly.csv&download=1",
      suggestedFilename: "monthly.csv",
    });
    expect(downloadBtn).toHaveClass("is-downloading");
    expect(downloadBtn).toHaveAttribute("aria-busy", "true");
    expect(within(downloadBtn).getByText("下载中…")).toBeInTheDocument();

    vi.useFakeTimers();
    await act(async () => {
      resolveDownload({ cancelled: false, saved_path: "C:\\Downloads\\monthly.csv", bytes_written: 1024 });
      await Promise.resolve();
    });

    expect(downloadBtn).toHaveClass("is-saved");
    expect(within(downloadBtn).getByText("已保存")).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(3100);
    });
    expect(downloadBtn).not.toHaveClass("is-saved");
    expect(within(downloadBtn).queryByText("已保存")).not.toBeInTheDocument();
  });

  it("支持取消下载静默复原、下载失败优雅提示、无上下文禁用态以及危险协议安全拦截", async () => {
    const user = userEvent.setup();
    downloadFileMock
      .mockResolvedValueOnce({ cancelled: true })
      .mockRejectedValueOnce(new HubError("file_not_found", 404, [], { serverMessage: "找不到指定的文件或目录" }));

    const { rerender } = render(
      <MarkdownView
        content={[
          "[打包下载](cloudhelm-file://workspace-archive/dist)",
          "[恶意穿越](cloudhelm-file://workspace/../secret.env)",
          "[危险脚本](javascript:alert(1))",
          "[外部文档](https://cloudhelm.dev/docs)",
        ].join("\n\n")}
        fileContext={{ workspaceId: "ws-9", generation: "gen-9" }}
      />,
    );

    // 恶意链接均降级为普通 span，不得渲染为 <a>
    expect(screen.getByText("恶意穿越").closest("a")).toBeNull();
    expect(screen.getByText("危险脚本").closest("a")).toBeNull();

    // 外链仍保持普通外链行为
    await user.click(screen.getByRole("link", { name: "外部文档" }));
    expect(windowOpenSpy).toHaveBeenCalledWith("https://cloudhelm.dev/docs", "_blank", "noopener,noreferrer");

    // 1. 取消下载 -> 安静复原
    const archiveBtn = screen.getByRole("button", { name: /打包下载/ });
    await user.click(archiveBtn);
    expect(downloadFileMock).toHaveBeenCalledWith({
      generation: "gen-9",
      route: "/api/workspaces/ws-9/archive?path=dist&format=zip",
      suggestedFilename: "dist.zip",
    });
    expect(archiveBtn).not.toHaveClass("is-saved");
    expect(archiveBtn).not.toHaveClass("is-error");

    // 2. 下载失败 -> 行内展示错误，不崩溃
    await user.click(archiveBtn);
    await waitFor(() => {
      expect(archiveBtn).toHaveClass("is-error");
      expect(within(archiveBtn).getByText(/下载失败/)).toBeInTheDocument();
    });

    // 3. 无上下文 -> 禁用态且点击不触发下载
    downloadFileMock.mockClear();
    rerender(
      <MarkdownView
        content="[打包下载](cloudhelm-file://workspace-archive/dist)"
      />,
    );
    const disabledBtn = screen.getByRole("button", { name: /打包下载/ });
    expect(disabledBtn).toHaveClass("is-disabled");
    expect(disabledBtn).toHaveAttribute("aria-disabled", "true");
    expect(disabledBtn).toHaveAttribute("title", "当前视图未关联工作区或仓库");
    await user.click(disabledBtn);
    expect(downloadFileMock).not.toHaveBeenCalled();
  });

  it("AgentThreadFeed 将 fileContext 透传给助手回复与用户消息中的 MarkdownView", async () => {
    const user = userEvent.setup();
    downloadFileMock.mockResolvedValue({ cancelled: false, saved_path: "C:\\out.zip" });

    const base = buildInitialThreadState(null, "sess-01");
    const state = {
      ...base,
      items: [
        {
          kind: "user_message" as const,
          key: "u-1",
          source: "timeline" as const,
          runId: null,
          inputId: "inp-1",
          senderKind: "human" as const,
          text: "已上传：[uploads/input.csv](cloudhelm-file://workspace/uploads/input.csv)",
          createdAt: "2026-12-29T02:00:00Z",
        },
        {
          kind: "assistant_text" as const,
          key: "a-1",
          source: "timeline" as const,
          runId: "run-1",
          text: "处理完成，请下载 [结果包.zip](cloudhelm-file://workspace-archive/output)",
          streaming: false,
          createdAt: "2026-12-29T02:01:00Z",
        },
      ],
    };

    render(
      <AgentThreadFeed
        state={state}
        fileContext={{ workspaceId: "ws-feed-1", generation: "gen-feed" }}
      />,
    );

    await user.click(screen.getByRole("button", { name: /uploads\/input\.csv/ }));
    expect(downloadFileMock).toHaveBeenCalledWith({
      generation: "gen-feed",
      route: "/api/workspaces/ws-feed-1/raw?path=uploads%2Finput.csv&download=1",
      suggestedFilename: "input.csv",
    });

    await user.click(screen.getByRole("button", { name: /结果包\.zip/ }));
    expect(downloadFileMock).toHaveBeenCalledWith({
      generation: "gen-feed",
      route: "/api/workspaces/ws-feed-1/archive?path=output&format=zip",
      suggestedFilename: "output.zip",
    });
  });
});

describe("AgentComposer 直接 Ctrl+V 粘贴、拖拽上传、缩略图预览与随消息发送", () => {
  let createObjectUrlMock: ReturnType<typeof vi.fn>;
  let revokeObjectUrlMock: ReturnType<typeof vi.fn>;
  let originalCreateObjectUrl: typeof URL.createObjectURL | undefined;
  let originalRevokeObjectUrl: typeof URL.revokeObjectURL | undefined;

  beforeEach(() => {
    sessionStorage.clear();
    downloadFileMock.mockReset();
    pickAndUploadFilesMock.mockReset();
    uploadInlineFilesMock.mockReset();
    unlistenMock.mockReset();
    progressListener = null;

    let blobSeq = 1;
    originalCreateObjectUrl = URL.createObjectURL;
    originalRevokeObjectUrl = URL.revokeObjectURL;
    createObjectUrlMock = vi.fn(() => `blob:cloudhelm-preview-${blobSeq++}`);
    revokeObjectUrlMock = vi.fn();
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      writable: true,
      value: createObjectUrlMock,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      writable: true,
      value: revokeObjectUrlMock,
    });
  });

  afterEach(() => {
    sessionStorage.clear();
    Object.defineProperty(URL, "createObjectURL", {
      configurable: true,
      writable: true,
      value: originalCreateObjectUrl,
    });
    Object.defineProperty(URL, "revokeObjectURL", {
      configurable: true,
      writable: true,
      value: originalRevokeObjectUrl,
    });
  });

  it("composeMessageWithUploads、bytesToBase64 与 normalizeInlineUploadFilename 行为正确", () => {
    expect(composeMessageWithUploads("", ["uploads/data.csv"])).toBe(
      "我已上传以下文件到工作区，请查收并处理：\n\n已上传到工作区的文件：\n- [uploads/data.csv](cloudhelm-file://workspace/uploads/data.csv)",
    );

    expect(composeMessageWithUploads("请核对这份文档", ["uploads/需求 说明.pdf"])).toBe(
      "请核对这份文档\n\n已上传到工作区的文件：\n- [uploads/需求 说明.pdf](cloudhelm-file://workspace/uploads/%E9%9C%80%E6%B1%82%20%E8%AF%B4%E6%98%8E.pdf)",
    );

    // Base64 编码：空数组、PNG 魔数与超大分块数组均稳定无栈溢出
    expect(bytesToBase64(new Uint8Array([]))).toBe("");
    expect(bytesToBase64(new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]))).toBe("iVBORw0KGgo=");
    const large = new Uint8Array(150_000);
    for (let i = 0; i < large.length; i += 1) large[i] = i & 0xff;
    expect(bytesToBase64(large).length).toBe(Math.ceil(large.length / 3) * 4);

    // 文件名规范化：匿名/通用截图按时间序号命名，普通文件保留原名并过滤非法字符
    const fixedDate = new Date(2026, 11, 29, 20, 10, 5);
    const used = new Set<string>();
    expect(
      normalizeInlineUploadFilename({ name: "image.png", type: "image/png" }, 1, "paste", fixedDate, used),
    ).toBe("pasted-20261229-201005-1.png");
    expect(
      normalizeInlineUploadFilename({ name: "", type: "image/webp" }, 2, "paste", fixedDate, used),
    ).toBe("pasted-20261229-201005-2.webp");
    expect(
      normalizeInlineUploadFilename({ name: "接口:说明*v1.pdf", type: "application/pdf" }, 3, "paste", fixedDate, used),
    ).toBe("接口_说明_v1.pdf");
    expect(
      normalizeInlineUploadFilename({ name: "../escape.txt", type: "text/plain" }, 4, "drop", fixedDate, used),
    ).toBe("escape.txt");
    expect(
      normalizeInlineUploadFilename({ name: "report.csv", type: "text/csv" }, 5, "drop", fixedDate, used),
    ).toBe("report.csv");
    // 重名自动去重追加后缀
    expect(
      normalizeInlineUploadFilename({ name: "report.csv", type: "text/csv" }, 6, "drop", fixedDate, used),
    ).toBe("report-2.csv");
  });

  it("仅保留极简回形针按钮（无复杂展开菜单），占位文案提示 Ctrl+V，未就绪/运行中置灰且粘贴不静默失败", async () => {
    const hub = createMockHub();
    const { rerender } = render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="idle"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        workspaceId={null}
        workspaceMaterialized={false}
      />,
    );

    const textarea = screen.getByLabelText("输入发给 Agent 的消息");
    expect(textarea).toHaveAttribute(
      "placeholder",
      "输入消息（支持直接 Ctrl+V 粘贴截图或文件，Enter 发送）",
    );

    const attachBtn = screen.getByRole("button", { name: "上传文件" });
    expect(attachBtn).toBeDisabled();
    expect(attachBtn).toHaveAttribute("title", "工作区准备好后可在这里直接上传文件");
    // 不再存在旧的「更多上传方式」下拉菜单按钮
    expect(screen.queryByRole("button", { name: "更多上传方式" })).not.toBeInTheDocument();

    // 工作区未就绪时粘贴截图：必须阻止默认行为并显示清晰提示，不静默失败
    const shot = new File([new Uint8Array([0x89, 0x50, 0x4e, 0x47])], "image.png", { type: "image/png" });
    const pasteEvent1 = fireEvent.paste(textarea, {
      clipboardData: { files: [shot], items: [] },
    });
    expect(pasteEvent1).toBe(false); // preventDefault 被调用
    expect(uploadInlineFilesMock).not.toHaveBeenCalled();
    const alert1 = await screen.findByRole("alert");
    expect(alert1).toHaveTextContent("暂不能上传");
    expect(alert1).toHaveTextContent("工作区准备好后可在这里直接上传文件");

    // 切到 Agent 运行中状态：同样置灰并在粘贴时给出明确原因
    rerender(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="running"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        workspaceId="ws-01"
        workspaceMaterialized
      />,
    );
    expect(attachBtn).toBeDisabled();
    expect(attachBtn).toHaveAttribute("title", "Agent 正在运行，等待本轮结束或暂停后可上传文件");

    const pasteEvent2 = fireEvent.paste(textarea, {
      clipboardData: { files: [shot], items: [] },
    });
    expect(pasteEvent2).toBe(false);
    expect(uploadInlineFilesMock).not.toHaveBeenCalled();
    const alert2 = await screen.findByRole("alert");
    expect(alert2).toHaveTextContent("Agent 正在运行");
  });

  it("支持直接 Ctrl+V 粘贴截图展示 32x32 缩略图、粘贴多文件去重、纯文本不拦截、拖拽高亮上传、移除清理 URL 并发送", async () => {
    const user = userEvent.setup();
    const command = vi.fn<Hub["command"]>(async () => ({ ok: true }));
    const onWorkspaceFilesChanged = vi.fn();
    const onAfterWrite = vi.fn();
    const hub = createMockHub({ command });

    let resolvePasteUpload!: (reply: UploadInlineFilesReply) => void;
    let capturedTransferId = "";
    let pastedFilename = "";
    uploadInlineFilesMock
      .mockImplementationOnce(options => {
        capturedTransferId = options.transferId ?? "";
        pastedFilename = options.files[0]?.filename ?? "";
        return new Promise<UploadInlineFilesReply>(resolve => { resolvePasteUpload = resolve; });
      })
      .mockImplementationOnce(async options => ({
        status: 200,
        body: {
          uploaded_paths: options.files.map(f => `uploads/${f.filename}`),
          total_bytes: 10,
        },
        transfer_id: options.transferId ?? "t-2",
        files_count: options.files.length,
        total_bytes: 10,
      }))
      .mockImplementationOnce(async options => ({
        status: 200,
        body: {
          uploaded_paths: options.files.map(f => `uploads/${f.filename}`),
          total_bytes: 12,
        },
        transfer_id: options.transferId ?? "t-3",
        files_count: options.files.length,
        total_bytes: 12,
      }));

    render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="idle"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        workspaceId="ws-01"
        workspaceMaterialized
        workspaceRevision={5}
        onWorkspaceFilesChanged={onWorkspaceFilesChanged}
        onAfterWrite={onAfterWrite}
      />,
    );

    const textarea = screen.getByLabelText("输入发给 Agent 的消息");
    const composerCard = textarea.closest(".ch-composer-card") as HTMLElement;

    // 1. 纯文本粘贴：绝不阻止默认行为、不触发上传
    const textPasteAllowed = fireEvent.paste(textarea, {
      clipboardData: {
        files: [],
        items: [{ kind: "string", type: "text/plain", getAsFile: () => null }],
      },
    });
    expect(textPasteAllowed).toBe(true);
    expect(uploadInlineFilesMock).not.toHaveBeenCalled();

    // 2. Ctrl+V 粘贴截图（image.png）：自动时间戳命名 + Base64 编码 + 实时进度 + 缩略图预览
    const pngBytes = new Uint8Array([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
    const shotFile = new File([pngBytes], "image.png", { type: "image/png" });
    const imagePasteAllowed = fireEvent.paste(textarea, {
      clipboardData: {
        files: [shotFile],
        items: [{ kind: "file", type: "image/png", getAsFile: () => shotFile }],
      },
    });
    expect(imagePasteAllowed).toBe(false);

    await waitFor(() => {
      expect(uploadInlineFilesMock).toHaveBeenCalledTimes(1);
    });
    expect(pastedFilename).toMatch(/^pasted-\d{8}-\d{6}-1\.png$/);
    expect(uploadInlineFilesMock).toHaveBeenNthCalledWith(1, expect.objectContaining({
      generation: "gen-main",
      route: "/api/workspaces/ws-01/files/upload",
      targetDir: "uploads",
      expectedWorkspaceRevision: 5,
      files: [
        {
          filename: pastedFilename,
          contentBase64: "iVBORw0KGgo=",
          contentType: "image/png",
        },
      ],
    }));

    // 实时上传进度条
    expect(capturedTransferId).not.toBe("");
    act(() => {
      progressListener?.({
        transfer_id: capturedTransferId,
        direction: "upload",
        phase: "uploading",
        sent_bytes: 512,
        total_bytes: 1024,
        current_file: pastedFilename,
        files_count: 1,
      });
    });
    expect(screen.getByRole("progressbar", { name: "文件上传进度" })).toHaveAttribute("aria-valuenow", "50");

    // 模拟上传完成
    await act(async () => {
      resolvePasteUpload({
        status: 200,
        body: {
          uploaded_paths: [`uploads/${pastedFilename}`],
          total_bytes: pngBytes.byteLength,
        },
        transfer_id: capturedTransferId,
        files_count: 1,
        total_bytes: pngBytes.byteLength,
      });
      await Promise.resolve();
    });

    expect(onWorkspaceFilesChanged).toHaveBeenCalledTimes(1);
    expect(createObjectUrlMock).toHaveBeenCalledTimes(1);
    const uploadRegion = screen.getByRole("region", { name: "已上传的附件文件" });
    const thumbImg = within(uploadRegion).getByRole("img", { name: pastedFilename });
    expect(thumbImg).toHaveClass("ch-composer-upload-thumb");
    expect(thumbImg).toHaveAttribute("src", "blob:cloudhelm-preview-1");

    // 3. 通过 clipboardData.items 兜底粘贴普通文件（files 为空时依然能提取）
    const csvFile = new File(["a,b\n1,2\n"], "sales.csv", { type: "text/csv" });
    fireEvent.paste(textarea, {
      clipboardData: {
        files: [],
        items: [{ kind: "file", type: "text/csv", getAsFile: () => csvFile }],
      },
    });
    await waitFor(() => {
      expect(within(uploadRegion).getByText("sales.csv")).toBeInTheDocument();
    });

    // 4. 拖拽文件进入输入框容器：柔和虚线高亮 + 松开即可上传到工作区提示
    const droppedFile = new File(["hello drop!"], "notes.md", { type: "text/markdown" });
    fireEvent.dragEnter(composerCard, {
      dataTransfer: { types: ["Files"], files: [droppedFile] },
    });
    expect(composerCard).toHaveClass("is-drag-over");
    expect(screen.getByText("松开即可上传到工作区")).toBeInTheDocument();

    fireEvent.drop(composerCard, {
      dataTransfer: { types: ["Files"], files: [droppedFile], items: [] },
    });
    expect(composerCard).not.toHaveClass("is-drag-over");
    await waitFor(() => {
      expect(within(uploadRegion).getByText("notes.md")).toBeInTheDocument();
    });
    expect(uploadInlineFilesMock).toHaveBeenCalledTimes(3);

    // 5. 移除截图芯片：释放其 ObjectURL
    await user.click(screen.getByRole("button", { name: `移除附件引用 uploads/${pastedFilename}` }));
    expect(revokeObjectUrlMock).toHaveBeenCalledWith("blob:cloudhelm-preview-1");
    expect(within(uploadRegion).queryByRole("img")).not.toBeInTheDocument();
    expect(within(uploadRegion).getByText("sales.csv")).toBeInTheDocument();
    expect(within(uploadRegion).getByText("notes.md")).toBeInTheDocument();

    // 6. 正文为空时依然允许直接发送并附带 cloudhelm-file://workspace/<path> 链接
    const sendBtn = screen.getByRole("button", { name: "发送" });
    expect(sendBtn).toBeEnabled();
    await user.click(sendBtn);

    expect(command).toHaveBeenCalledTimes(1);
    expect(command).toHaveBeenCalledWith(
      "/api/tasks/task-01/agent-sessions/sess-01/messages",
      {
        expected_version: 9,
        expected_control_revision: 4,
        expected_input_validity_revision: 2,
        content: [
          "我已上传以下文件到工作区，请查收并处理：",
          "",
          "已上传到工作区的文件：",
          "- [uploads/sales.csv](cloudhelm-file://workspace/uploads/sales.csv)",
          "- [uploads/notes.md](cloudhelm-file://workspace/uploads/notes.md)",
        ].join("\n"),
        mode: "queue",
        interrupt_streaming: false,
      },
      "POST",
      { lockKey: "session:sess-01:send", suppressErrorToast: true },
    );
    expect(onAfterWrite).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("region", { name: "已上传的附件文件" })).not.toBeInTheDocument();
  });

  it("点击极简回形针按钮调用 pickAndUploadFiles(files)，取消选择静默，错误清晰提示并可关闭", async () => {
    const user = userEvent.setup();
    const onWorkspaceFilesChanged = vi.fn();
    const hub = createMockHub();

    pickAndUploadFilesMock
      .mockResolvedValueOnce({ cancelled: true })
      .mockResolvedValueOnce({
        cancelled: false,
        status: 200,
        body: { uploaded_paths: ["uploads/spec.pdf"], total_bytes: 2048 },
      })
      .mockRejectedValueOnce(new HubError("workspace_agent_running", 409));

    uploadInlineFilesMock.mockRejectedValueOnce(
      new HubError("file_upload_too_large", 413, [], {
        serverMessage: "上传文件总大小超过上限",
      }),
    );

    render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="idle"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        workspaceId="ws-01"
        workspaceMaterialized
        workspaceRevision={3}
        onWorkspaceFilesChanged={onWorkspaceFilesChanged}
      />,
    );

    const attachBtn = screen.getByRole("button", { name: "上传文件" });
    expect(attachBtn).toHaveAttribute(
      "title",
      "选择文件上传（也支持直接 Ctrl+V 粘贴截图/文件）",
    );

    // 1. 取消选择不报错、不刷新工作区
    await user.click(attachBtn);
    expect(pickAndUploadFilesMock).toHaveBeenNthCalledWith(1, expect.objectContaining({
      route: "/api/workspaces/ws-01/files/upload",
      pickMode: "files",
      targetDir: "uploads",
      extractArchive: false,
      expectedWorkspaceRevision: 3,
    }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(onWorkspaceFilesChanged).not.toHaveBeenCalled();

    // 2. 选择文件上传成功并挂入芯片
    await user.click(attachBtn);
    const uploadRegion = await screen.findByRole("region", { name: "已上传的附件文件" });
    expect(within(uploadRegion).getByText("spec.pdf")).toBeInTheDocument();
    expect(onWorkspaceFilesChanged).toHaveBeenCalledTimes(1);

    // 3. 回形针上传遇 workspace_agent_running -> 友好错误提示并可关闭
    await user.click(attachBtn);
    const alert1 = await screen.findByRole("alert");
    expect(alert1).toHaveTextContent("上传失败");
    expect(alert1).toHaveTextContent("workspace_agent_running");
    expect(alert1).toHaveTextContent("Agent 正在运行");

    await user.click(screen.getByRole("button", { name: "关闭错误提示" }));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    // 4. 粘贴上传遇服务端错误 -> 展示后端中文说明与错误码，同时清理未采纳的图片 ObjectURL
    const textarea = screen.getByLabelText("输入发给 Agent 的消息");
    const bigImg = new File([new Uint8Array([1, 2, 3, 4])], "screen.png", { type: "image/png" });
    fireEvent.paste(textarea, {
      clipboardData: { files: [bigImg], items: [] },
    });
    const alert2 = await screen.findByRole("alert");
    expect(alert2).toHaveTextContent("上传文件总大小超过上限");
    expect(alert2).toHaveTextContent("file_upload_too_large");
    expect(revokeObjectUrlMock).toHaveBeenCalledWith("blob:cloudhelm-preview-1");
  });
});
