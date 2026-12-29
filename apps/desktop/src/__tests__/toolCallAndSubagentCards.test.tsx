import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi, type MockInstance } from "vitest";
import { HubError } from "../api";
import {
  AgentThreadFeed,
  buildInitialThreadState,
  describeOperationId,
  extractOperationIdFromToolItem,
  formatActivitySummary,
  formatElapsedSeconds,
  formatOperationStateLabel,
  groupFeedItems,
  SubagentCard,
  ToolActivityGroup,
  ToolCallCard,
  type SubagentEventFeedItem,
  type ToolCallFeedItem,
} from "../components/agent-conversation";
import { UxModeProvider } from "../lib/uxMode";
import type { AgentToolIoView, ProjectOperationDetailView, TaskAgentSessionSummary } from "../types";
import type { Hub } from "../useHub";

const invokeMock = vi.fn<(...args: unknown[]) => Promise<unknown>>(async () => undefined);
const isTauriMock = vi.fn(() => false);

vi.mock("@tauri-apps/api/core", () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
  isTauri: () => isTauriMock(),
}));

function createToolItem(overrides: Partial<ToolCallFeedItem> = {}): ToolCallFeedItem {
  return {
    kind: "tool_call",
    key: "tool:call-01",
    source: "timeline",
    turnSeq: 1,
    runId: "run-01",
    toolCallId: "call-01",
    toolName: "workspace_apply_patch",
    action: "workspace.apply_patch",
    displayKind: "diff",
    toolStatus: "returned",
    operationId: "op-tool-01",
    summary: "更新路由配置",
    argumentsSummary: "path=apps/hub/router.py",
    outputSummary: null,
    hasFullIo: false,
    durationMs: 1250,
    ok: true,
    createdAt: "2026-12-29T02:00:00Z",
    ...overrides,
  };
}

function createToolIo(overrides: Partial<AgentToolIoView> = {}): AgentToolIoView {
  return {
    session_id: "sess-01",
    run_id: "run-01",
    tool_call_id: "call-01",
    tool_name: "workspace_apply_patch",
    action: "workspace.apply_patch",
    display_kind: "diff",
    arguments: {},
    output: {},
    ok: true,
    duration_ms: 1250,
    truncated: false,
    created_at: "2026-12-29T02:00:00Z",
    finished_at: "2026-12-29T02:00:01Z",
    ...overrides,
  };
}

function createSubagentItem(overrides: Partial<SubagentEventFeedItem> = {}): SubagentEventFeedItem {
  return {
    kind: "subagent_event",
    key: "subagent:child-01",
    source: "timeline",
    turnSeq: 5,
    runId: "run-01",
    toolCallId: "call-sub-01",
    childSessionId: "child-01",
    event: "spawned",
    title: "重构鉴权中间件",
    accessMode: "write_isolated",
    state: "queued",
    branch: "feat/auth-sub",
    summary: "已完成 **JWT 校验** 并补齐 `refresh` 测试。",
    changedFiles: ["apps/hub/auth.py", "tests/test_auth.py"],
    integratedCommit: "a1b2c3d4e5f67890",
    conflicts: [],
    reason: null,
    createdAt: "2026-12-29T02:00:00Z",
    ...overrides,
  };
}

function createChildSummary(overrides: Partial<TaskAgentSessionSummary> = {}): TaskAgentSessionSummary {
  return {
    session_id: "child-01",
    version: 2,
    state: "running",
    parent_session_id: "sess-01",
    session_kind: "subagent_write",
    title: "重构鉴权中间件",
    work_item_id: null,
    policy: null,
    last_activity_at: "2026-12-29T02:01:00Z",
    last_context_tokens: 18000,
    last_context_window_tokens: 200000,
    last_output_tps: 38.4,
    last_metrics: null,
    cumulative_usage: null,
    runs: [],
    ...overrides,
  };
}

describe("ToolCallCard 与 SubagentCard", () => {
  let windowOpenSpy: MockInstance;

  beforeEach(() => {
    localStorage.clear();
    invokeMock.mockReset();
    invokeMock.mockResolvedValue(undefined);
    isTauriMock.mockReset();
    isTauriMock.mockReturnValue(false);
    windowOpenSpy = vi.spyOn(window, "open").mockImplementation(() => null);
  });

  afterEach(() => {
    localStorage.clear();
    windowOpenSpy.mockRestore();
  });

  it("ToolCallCard 折叠态单行展示中文动作名、关键参数摘要、执行状态与耗时", () => {
    const { container, rerender } = render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            action: "workspace.apply_patch",
            argumentsSummary: "path=apps/hub/router.py edits=2",
            toolStatus: "returned",
            ok: true,
            durationMs: 1250,
          })}
        />
      </UxModeProvider>,
    );

    const headBtn = screen.getByRole("button");
    expect(headBtn).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText("编辑文件")).toBeInTheDocument();
    expect(screen.getByText("apps/hub/router.py")).toBeInTheDocument();
    expect(screen.getByLabelText("已完成")).toBeInTheDocument();
    expect(screen.getByText("1.3s")).toBeInTheDocument();
    expect(container.querySelector(".ch-tool-body")).toBeNull();

    // 运行中状态
    rerender(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            action: "sandbox.exec",
            argumentsSummary: "argv=pytest -q tests/test_api.py",
            displayKind: "terminal",
            toolStatus: "executing",
            ok: null,
            durationMs: null,
          })}
        />
      </UxModeProvider>,
    );
    expect(screen.getByText("执行命令")).toBeInTheDocument();
    expect(screen.getByText("pytest -q tests/test_api.py")).toBeInTheDocument();
    expect(screen.getByText("执行中")).toBeInTheDocument();

    // 失败状态展示 .is-failed 与「失败」标记
    rerender(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            action: "workspace.run_test",
            argumentsSummary: "query=auth_flow",
            displayKind: "terminal",
            toolStatus: "returned",
            ok: false,
            durationMs: 340,
          })}
        />
      </UxModeProvider>,
    );
    expect(container.querySelector(".ch-tool-card")).toHaveClass("is-failed");
    expect(screen.getByText("运行测试")).toBeInTheDocument();
    expect(screen.getByText("auth_flow")).toBeInTheDocument();
    expect(screen.getByText("失败")).toBeInTheDocument();
    expect(screen.getByText("340ms")).toBeInTheDocument();
  });

  it("按 6 种 display_kind（diff、terminal、code、search、subagent、json）分别渲染对应视图", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);
    const onSelectSubagent = vi.fn();

    // 1. diff 视图
    const diffIo = createToolIo({
      display_kind: "diff",
      arguments: {
        path: "apps/hub/router.py",
        edits: [{ old_text: "timeout = 5", new_text: "timeout = 15\nretries = 3" }],
      },
      output: { lines_added: 2, lines_removed: 1 },
    });
    const { container, unmount: unmountDiff } = render(
      <UxModeProvider>
        <ToolCallCard item={createToolItem({ displayKind: "diff" })} cachedIo={diffIo} defaultExpanded />
      </UxModeProvider>,
    );
    expect(container.querySelector(".ch-tool-card")).toHaveClass("is-wide");
    expect(screen.getByText("修改")).toBeInTheDocument();
    expect(container.querySelector(".ch-tool-diff-add")?.textContent).toBe("+2");
    expect(container.querySelector(".ch-tool-diff-del")?.textContent).toBe("-1");
    expect(container.querySelectorAll(".ch-tool-diff-row.del")).toHaveLength(1);
    expect(container.querySelectorAll(".ch-tool-diff-row.add")).toHaveLength(2);
    unmountDiff();

    // 2. terminal 视图
    const termIo = createToolIo({
      display_kind: "terminal",
      action: "sandbox.exec",
      tool_name: "sandbox_exec",
      arguments: { argv: ["pytest", "-q"], working_dir: "apps/hub" },
      output: { exit_code: 1, stdout: "1 passed", stderr: "AssertionError: status 500" },
      ok: false,
      duration_ms: 820,
    });
    const { container: termContainer, unmount: unmountTerm } = render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            action: "sandbox.exec",
            toolName: "sandbox_exec",
            displayKind: "terminal",
            ok: false,
            durationMs: 820,
          })}
          cachedIo={termIo}
          defaultExpanded
        />
      </UxModeProvider>,
    );
    expect(termContainer.querySelector(".ch-tool-term")).not.toBeNull();
    expect(screen.getByText("$ pytest -q (apps/hub)")).toBeInTheDocument();
    expect(termContainer.querySelector(".ch-tool-term-exit.err")?.textContent).toBe("exit 1");
    expect(screen.getByText("1 passed")).toBeInTheDocument();
    expect(termContainer.querySelector(".ch-tool-term-stderr")?.textContent).toBe("AssertionError: status 500");
    unmountTerm();

    // 3. code 视图（文件路径、起始行号、Prism 语法高亮）
    const codeIo = createToolIo({
      display_kind: "code",
      action: "workspace.read_file",
      tool_name: "workspace_read_file",
      arguments: { path: "apps/hub/service.py", start_line: 10 },
      output: {
        path: "apps/hub/service.py",
        start_line: 10,
        end_line: 12,
        total_lines: 80,
        content: "def handle():\n    return 200\n# done",
      },
    });
    const { container: codeContainer, unmount: unmountCode } = render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            action: "workspace.read_file",
            toolName: "workspace_read_file",
            displayKind: "code",
          })}
          cachedIo={codeIo}
          defaultExpanded
        />
      </UxModeProvider>,
    );
    expect(screen.getByText("apps/hub/service.py")).toBeInTheDocument();
    expect(screen.getByText("L10–L12 / 80")).toBeInTheDocument();
    expect(Array.from(codeContainer.querySelectorAll(".ch-tool-code-ln")).map(el => el.textContent)).toEqual([
      "10",
      "11",
      "12",
    ]);
    const codeTokenStyles = Array.from(codeContainer.querySelectorAll("pre.ch-tool-code-pre span[style]"))
      .map(el => el.getAttribute("style") ?? "")
      .join(";");
    expect(codeTokenStyles).toContain("--syntax-keyword");
    unmountCode();

    // 4a. search 视图 - 代码按文件分组命中
    const codeSearchIo = createToolIo({
      display_kind: "search",
      action: "workspace.search",
      tool_name: "workspace_search",
      arguments: { query: "verify_token", glob: "*.py" },
      output: {
        matches: [
          { path: "apps/hub/auth.py", line: 12, snippet: "def verify_token(raw):" },
          { path: "apps/hub/auth.py", line: 45, snippet: "return verify_token(header)" },
          { path: "tests/test_auth.py", line: 8, snippet: "assert verify_token('ok')" },
        ],
      },
    });
    const { container: searchContainer, unmount: unmountCodeSearch } = render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            action: "workspace.search",
            toolName: "workspace_search",
            displayKind: "search",
          })}
          cachedIo={codeSearchIo}
          defaultExpanded
        />
      </UxModeProvider>,
    );
    expect(screen.getByText("3 处命中")).toBeInTheDocument();
    const fileGroups = searchContainer.querySelectorAll(".ch-tool-search-file");
    expect(fileGroups).toHaveLength(2);
    expect(within(fileGroups[0] as HTMLElement).getByText("apps/hub/auth.py")).toBeInTheDocument();
    expect(within(fileGroups[0] as HTMLElement).getByText("2")).toBeInTheDocument();
    expect(within(fileGroups[1] as HTMLElement).getByText("tests/test_auth.py")).toBeInTheDocument();
    unmountCodeSearch();

    // 4b. search 视图 - 网页搜索外链与安全协议校验
    const webSearchIo = createToolIo({
      display_kind: "search",
      action: "web.search",
      tool_name: "web_search",
      arguments: { query: "pydantic-ai stream" },
      output: {
        results: [
          { title: "官方文档", url: "https://ai.pydantic.dev/docs", snippet: "Streaming guide" },
          { title: "恶意链接", url: "javascript:alert(1)", snippet: "blocked" },
        ],
      },
    });
    const { unmount: unmountWebSearch } = render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            action: "web.search",
            toolName: "web_search",
            displayKind: "search",
          })}
          cachedIo={webSearchIo}
          defaultExpanded
        />
      </UxModeProvider>,
    );
    expect(screen.getByText("2 条结果")).toBeInTheDocument();
    const safeWebLink = screen.getByRole("link", { name: "官方文档" });
    await user.click(safeWebLink);
    expect(windowOpenSpy).toHaveBeenCalledWith(
      "https://ai.pydantic.dev/docs",
      "_blank",
      "noopener,noreferrer",
    );
    expect(screen.getByText("恶意链接").closest("a")).toBeNull();
    unmountWebSearch();

    // 5. subagent 视图
    const subagentIo = createToolIo({
      display_kind: "subagent",
      action: "subagent.spawn",
      tool_name: "agent_spawn",
      arguments: { title: "修复前端构建" },
      output: {
        child_session_id: "child-99",
        title: "修复前端构建",
        summary: "已定位 Vite 依赖冲突并完成修复",
        changed_files: ["apps/desktop/package.json"],
      },
    });
    const { unmount: unmountSub } = render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            action: "subagent.spawn",
            toolName: "agent_spawn",
            displayKind: "subagent",
          })}
          cachedIo={subagentIo}
          onSelectSubagent={onSelectSubagent}
          defaultExpanded
        />
      </UxModeProvider>,
    );
    expect(screen.getByText("修复前端构建")).toBeInTheDocument();
    expect(screen.getByText("child-99")).toBeInTheDocument();
    expect(screen.getByText("已定位 Vite 依赖冲突并完成修复")).toBeInTheDocument();
    expect(screen.getByText("apps/desktop/package.json")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "切换到子会话" }));
    expect(onSelectSubagent).toHaveBeenCalledWith("child-99");
    unmountSub();

    // 6. json 视图（格式化 JSON 与复制）
    const jsonIo = createToolIo({
      display_kind: "json",
      action: "task.read",
      tool_name: "task_read",
      arguments: { task_id: "task-01", include_runs: true },
      output: { state: "active", version: 5 },
    });
    const { container: jsonContainer } = render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            action: "task.read",
            toolName: "task_read",
            displayKind: "json",
          })}
          cachedIo={jsonIo}
          defaultExpanded
        />
      </UxModeProvider>,
    );
    const jsonPres = Array.from(jsonContainer.querySelectorAll("pre.ch-tool-json-pre"));
    expect(jsonPres).toHaveLength(2);
    expect(jsonPres[0].textContent).toContain('"include_runs": true');
    expect(jsonPres[1].textContent).toContain('"version": 5');
    const jsonTokenStyles = Array.from(jsonContainer.querySelectorAll("pre.ch-tool-json-pre span[style]"))
      .map(el => el.getAttribute("style") ?? "")
      .join(";");
    expect(jsonTokenStyles).toContain("--syntax-attr");
    await user.click(screen.getByRole("button", { name: "复制 JSON" }));
    expect(writeText).toHaveBeenCalledWith(
      expect.stringContaining('"include_runs": true'),
    );
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "已复制" })).toBeInTheDocument();
    });
  });

  it("has_full_io=true 展开时按需调用 loadToolIo，支持失败重试与 truncated 62 KiB 提示", async () => {
    const user = userEvent.setup();
    const resolvedIo = createToolIo({
      tool_call_id: "call-lazy-01",
      display_kind: "json",
      action: "workspace.status",
      tool_name: "workspace_status",
      arguments: { verbose: true },
      output: { dirty_files: ["a.py"] },
      truncated: true,
    });

    const loadToolIo = vi
      .fn<(toolCallId: string, options?: { force?: boolean }) => Promise<AgentToolIoView>>()
      .mockRejectedValueOnce(new HubError("tool_io_unavailable", 503))
      .mockResolvedValueOnce(resolvedIo);

    render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            toolCallId: "call-lazy-01",
            action: "workspace.status",
            toolName: "workspace_status",
            displayKind: "json",
            argumentsSummary: "verbose=true",
            outputSummary: "预览摘要",
            hasFullIo: true,
          })}
          loadToolIo={loadToolIo}
        />
      </UxModeProvider>,
    );

    // 折叠态不得提前发起加载
    expect(loadToolIo).not.toHaveBeenCalled();

    // 点击展开后自动触发 loadToolIo，首次失败展示错误与重试按钮
    await user.click(screen.getByRole("button", { name: /查看工作区状态/ }));
    expect(loadToolIo).toHaveBeenCalledTimes(1);
    expect(loadToolIo).toHaveBeenCalledWith("call-lazy-01", { force: false });

    expect(
      await screen.findByText("加载完整内容失败（tool_io_unavailable），当前展示脱敏预览。"),
    ).toBeInTheDocument();

    // 点击重试以 force: true 重新加载，成功后展示完整 JSON 与 62 KiB 截断提示
    await user.click(screen.getByRole("button", { name: "重试" }));
    expect(loadToolIo).toHaveBeenCalledTimes(2);
    expect(loadToolIo).toHaveBeenLastCalledWith("call-lazy-01", { force: true });

    expect(await screen.findByText(/"dirty_files"/)).toBeInTheDocument();
    expect(
      screen.getByText("内容超过单侧 62 KiB（63488 字节）上限，已展示脱敏后的主要部分。"),
    ).toBeInTheDocument();
  });

  it("专家模式下展示 tool_call_id、action 与可点击 operation_id，日常模式下隐藏", async () => {
    const user = userEvent.setup();
    const onOpenOperation = vi.fn();

    const { unmount } = render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            toolCallId: "call-exp-77",
            action: "workspace.run_lint",
            operationId: "op-lint-99",
          })}
          onOpenOperation={onOpenOperation}
          defaultExpanded
        />
      </UxModeProvider>,
    );

    // 日常模式不显示专家页脚
    expect(screen.queryByText("tool_call_id: call-exp-77")).not.toBeInTheDocument();
    unmount();

    // 切换专家模式重新挂载
    localStorage.setItem("cloudhelm-ux-mode", "expert");
    render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            toolCallId: "call-exp-77",
            action: "workspace.run_lint",
            operationId: "op-lint-99",
          })}
          onOpenOperation={onOpenOperation}
          defaultExpanded
        />
      </UxModeProvider>,
    );

    expect(screen.getByText("tool_call_id: call-exp-77")).toBeInTheDocument();
    expect(screen.getByText("action: workspace.run_lint")).toBeInTheDocument();
    const opBtn = screen.getByRole("button", { name: /operation: op-lint-99/ });
    await user.click(opBtn);
    expect(onOpenOperation).toHaveBeenCalledWith("op-lint-99");
  });

  it("SubagentCard 展示隔离写/只读徽标、实时状态同步、Markdown 摘要、已合并文件与冲突告警，并支持查看/续聊/二次确认停止", async () => {
    const user = userEvent.setup();
    const onOpenSession = vi.fn();
    const onContinueSession = vi.fn();
    const onStopSession = vi.fn(async () => {});

    const writeItem = createSubagentItem({
      conflicts: [
        { path: "apps/hub/auth.py", excerpt: "<<<<" },
        { path: "apps/hub/config.py" },
      ],
    });

    const { container, rerender } = render(
      <SubagentCard
        item={writeItem}
        sessionSummary={createChildSummary({ state: "running" })}
        onOpenSession={onOpenSession}
        onContinueSession={onContinueSession}
        onStopSession={onStopSession}
      />,
    );

    // 隔离写徽标 + 分支名
    expect(screen.getByText("隔离写")).toBeInTheDocument();
    expect(screen.getByText("· feat/auth-sub")).toBeInTheDocument();

    // 实时状态由 sessionSummary 覆盖为运行中
    expect(screen.getByText("运行中")).toBeInTheDocument();
    expect(screen.getByText("正在子会话中执行")).toBeInTheDocument();

    // MarkdownView 渲染摘要中的加粗与行内代码
    expect(container.querySelector(".ch-subagent-summary .ch-md strong")?.textContent).toBe("JWT 校验");
    expect(container.querySelector(".ch-subagent-summary .ch-md code")?.textContent).toBe("refresh");

    // integrated 合并文件与 7 位短提交号
    expect(screen.getByText("已合并改动（2 个文件）")).toBeInTheDocument();
    expect(screen.getByText("a1b2c3d")).toBeInTheDocument();
    expect(screen.getByText("tests/test_auth.py")).toBeInTheDocument();

    // 冲突告警
    const conflictAlert = screen.getByRole("alert");
    expect(within(conflictAlert).getByText("合并存在 2 处文件冲突，需继续处理")).toBeInTheDocument();
    expect(within(conflictAlert).getByText("apps/hub/config.py")).toBeInTheDocument();

    // 查看完整对话 & 继续发消息回调
    await user.click(screen.getByRole("button", { name: "查看完整对话" }));
    expect(onOpenSession).toHaveBeenCalledWith("child-01");
    await user.click(screen.getByRole("button", { name: "继续发消息" }));
    expect(onContinueSession).toHaveBeenCalledWith("child-01");

    // 停止子会话：弹出二次确认框，先取消不调用，再确认后调用 onStopSession
    await user.click(screen.getByRole("button", { name: "停止子会话" }));
    const confirmDialog = screen.getByRole("dialog", { name: "停止子会话" });
    expect(confirmDialog).toHaveTextContent("确认停止子 Agent「重构鉴权中间件」吗？");
    await user.click(within(confirmDialog).getByRole("button", { name: "取消" }));
    expect(onStopSession).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "停止子会话" }));
    const secondDialog = screen.getByRole("dialog", { name: "停止子会话" });
    await user.click(within(secondDialog).getByRole("button", { name: "确认停止" }));
    expect(onStopSession).toHaveBeenCalledWith("child-01");

    // 切换为只读且已完成的子 Agent：展示「只读」徽标，隐藏「继续发消息」与「停止子会话」
    rerender(
      <SubagentCard
        item={createSubagentItem({
          childSessionId: "child-ro-02",
          title: "安全代码审计",
          accessMode: "read_only",
          branch: null,
          state: "completed",
          changedFiles: [],
          integratedCommit: null,
          conflicts: [],
        })}
        sessionSummary={createChildSummary({
          session_id: "child-ro-02",
          session_kind: "subagent_readonly",
          title: "安全代码审计",
          state: "completed",
        })}
        onOpenSession={onOpenSession}
        onContinueSession={onContinueSession}
        onStopSession={onStopSession}
      />,
    );
    expect(screen.getByText("只读")).toBeInTheDocument();
    expect(screen.getByText("已完成")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "继续发消息" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "停止子会话" })).not.toBeInTheDocument();
  });

  it("ToolActivityGroup 汇总连续工具与思考步骤，并支持点击汇总行隐藏或展开明细", async () => {
    const user = userEvent.setup();
    const items = [
      createToolItem({
        key: "t-edit",
        toolCallId: "tc-edit",
        toolName: "workspace_apply_patch",
        action: "workspace.edit",
        displayKind: "diff",
        argumentsSummary: "path=app/server.py",
      }),
      createToolItem({
        key: "t-cmd",
        toolCallId: "tc-cmd",
        toolName: "sandbox_exec",
        action: "sandbox.exec",
        displayKind: "terminal",
        argumentsSummary: "argv=python3 -m py_compile app/server.py",
      }),
      {
        kind: "thinking" as const,
        key: "th-1",
        source: "timeline" as const,
        runId: "run-01",
        text: "确认语法检查通过后再补充运行态检查。",
        streaming: false,
        createdAt: "2026-12-29T02:00:00Z",
      },
      createToolItem({
        key: "t-other-1",
        toolCallId: "tc-other-1",
        toolName: "workspace_status",
        action: "workspace.status",
        displayKind: "json",
        argumentsSummary: "workspace_id=ws-1",
      }),
      createToolItem({
        key: "t-other-2",
        toolCallId: "tc-other-2",
        toolName: "task_read",
        action: "task.read",
        displayKind: "json",
        argumentsSummary: "task_id=task-1",
      }),
    ];

    expect(formatActivitySummary(items).label).toBe("已更改 1 个文件，已运行 1 条命令 和 已执行 2 项其他操作");

    render(
      <UxModeProvider>
        <ToolActivityGroup
          groupKey="group:t-edit"
          items={items}
          hasFollowingContent={false}
          thinkingOverrides={{}}
          onToggleThinking={vi.fn()}
        />
      </UxModeProvider>,
    );

    const summaryBtn = screen.getByRole("button", {
      name: /已更改 1 个文件，已运行 1 条命令 和 已执行 2 项其他操作/,
    });
    expect(summaryBtn).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("app/server.py")).toBeInTheDocument();

    // 点击汇总行隐藏明细
    await user.click(summaryBtn);
    expect(summaryBtn).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText("app/server.py")).not.toBeInTheDocument();

    // 再次点击汇总行重新展开
    await user.click(summaryBtn);
    expect(summaryBtn).toHaveAttribute("aria-expanded", "true");
    expect(screen.getByText("app/server.py")).toBeInTheDocument();
  });

  it("紧凑模式下展开宽工具不触发 is-wide 跳宽，且 JSON 视图空输入对象自动精简为单行提示", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);

    const diffIo = createToolIo({
      display_kind: "diff",
      arguments: {
        path: "apps/hub/router.py",
        edits: [{ old_text: "a = 1", new_text: "a = 2" }],
      },
      output: { lines_added: 1, lines_removed: 1 },
    });

    const { container: compactContainer, unmount: unmountCompact } = render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({ displayKind: "diff" })}
          cachedIo={diffIo}
          compact
          defaultExpanded
        />
      </UxModeProvider>,
    );
    const compactCard = compactContainer.querySelector(".ch-tool-card");
    expect(compactCard).toHaveClass("is-compact");
    expect(compactCard).toHaveClass("is-expanded");
    expect(compactCard).not.toHaveClass("is-wide");
    unmountCompact();

    const emptyArgsJsonIo = createToolIo({
      display_kind: "json",
      action: "task.read",
      tool_name: "task_read",
      arguments: {},
      output: { state: "active", stage: "developing" },
    });
    const { container: jsonContainer } = render(
      <UxModeProvider>
        <ToolCallCard
          item={createToolItem({
            action: "task.read",
            toolName: "task_read",
            displayKind: "json",
          })}
          cachedIo={emptyArgsJsonIo}
          compact
          defaultExpanded
        />
      </UxModeProvider>,
    );

    expect(screen.queryByText("结构化入参与结果")).not.toBeInTheDocument();
    expect(jsonContainer.querySelectorAll(".ch-tool-json-section")).toHaveLength(1);
    expect(screen.getByText("输出")).toBeInTheDocument();
    expect(screen.getByText("输入 {}")).toBeInTheDocument();
    expect(jsonContainer.querySelector("pre.ch-tool-json-pre")?.textContent).toContain('"stage": "developing"');

    await user.click(screen.getByRole("button", { name: "复制 JSON" }));
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining('"stage": "developing"'));
  });
});

function createOpDetail(
  overrides: {
    operation_id?: string;
    state?: string;
    code?: string | null;
    summary?: string | null;
    created_at?: string;
    updated_at?: string | null;
    detail?: Record<string, unknown>;
  } = {},
): ProjectOperationDetailView {
  return {
    summary: {
      operation_id: overrides.operation_id ?? "workspace-dev-env-prepare-8a2a0920abcdef1234567890abcdef12",
      kind: "development",
      owner_kind: "task",
      owner_id: "task-01",
      command_id: "cmd-01",
      record_id: overrides.operation_id ?? "workspace-dev-env-prepare-8a2a0920abcdef1234567890abcdef12",
      authorization_action: "operation.request",
      input_version: "1",
      control_revision: 1,
      owner_name: "修复支付回调",
      object_id: "ws-01",
      object_name: "dev-env-8a2a",
      task_id: "task-01",
      delivery_id: null,
      action: "prepare",
      state: overrides.state ?? "running",
      code: overrides.code ?? null,
      summary: overrides.summary === undefined ? "开发环境 prepare（profile-rev-1）" : overrides.summary,
      created_at: overrides.created_at ?? "2026-12-29T02:00:00Z",
      updated_at: overrides.updated_at ?? null,
    },
    detail: overrides.detail ?? {},
  };
}

function createOperationQueryHub(
  queryMock: ReturnType<typeof vi.fn>,
  availableActions: string[] = ["resource.read", "operation.query"],
): Hub {
  return {
    project: { project_id: "proj-demo" },
    availableActions,
    query: queryMock,
  } as unknown as Hub;
}

describe("异步操作格式化与实时进展条", () => {
  beforeEach(() => {
    localStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
    localStorage.clear();
  });

  it("describeOperationId、extractOperationIdFromToolItem、formatOperationStateLabel 与 formatElapsedSeconds 正确解析各类输入", () => {
    expect(describeOperationId("workspace-dev-env-prepare-8a2a0920")).toBe("准备开发环境");
    expect(describeOperationId("workspace-dev-env-dispose-11223344")).toBe("销毁开发环境");
    expect(describeOperationId("workspace-dev-env-resume-11223344")).toBe("恢复开发环境");
    expect(describeOperationId("workspace-dev-env-suspend-11223344")).toBe("暂停开发环境");
    expect(describeOperationId("workspace-candidate-aabbccdd")).toBe("冻结候选版本");
    expect(describeOperationId("workspace-materialize-aabbccdd")).toBe("准备工作区");
    expect(describeOperationId("build-operation-aabbccdd")).toBe("构建容器镜像");
    expect(describeOperationId("subagent-wait-aabbccdd")).toBe("等待子 Agent");
    expect(describeOperationId("custom-op-1234")).toBe("异步操作");

    // 按优先级提取 operation_id
    expect(extractOperationIdFromToolItem(
      { operationId: "op-direct", argumentsSummary: "operation_id=op-summary" },
      { arguments: { operation_id: "op-arg" }, output: { operation_id: "op-out" } },
    )).toBe("op-direct");
    expect(extractOperationIdFromToolItem(
      { operationId: null, argumentsSummary: "operation_id=op-summary" },
      { arguments: { operation_id: "op-arg" }, output: { operation_id: "op-out" } },
    )).toBe("op-arg");
    expect(extractOperationIdFromToolItem(
      { operationId: null, argumentsSummary: "operation_id=op-summary" },
      { arguments: {}, output: { operation_id: "op-out" } },
    )).toBe("op-out");
    expect(extractOperationIdFromToolItem(
      { operationId: null, argumentsSummary: "operation_id=workspace-dev-env-prepare-8a2a0920 timeout=300" },
      null,
    )).toBe("workspace-dev-env-prepare-8a2a0920");
    expect(extractOperationIdFromToolItem({ operationId: null, argumentsSummary: "path=a.py" }, null)).toBeNull();

    // 操作状态与色调映射
    expect(formatOperationStateLabel("pending")).toEqual({ label: "排队等待中", tone: "info" });
    expect(formatOperationStateLabel("queued")).toEqual({ label: "排队等待中", tone: "info" });
    expect(formatOperationStateLabel("running")).toEqual({ label: "后台执行中", tone: "info" });
    expect(formatOperationStateLabel("preparing")).toEqual({ label: "准备环境中", tone: "info" });
    expect(formatOperationStateLabel("succeeded")).toEqual({ label: "已完成", tone: "success" });
    expect(formatOperationStateLabel("registered")).toEqual({ label: "已登记完成", tone: "success" });
    expect(formatOperationStateLabel("failed")).toEqual({ label: "执行失败", tone: "danger" });
    expect(formatOperationStateLabel("unknown")).toEqual({ label: "结果待核对", tone: "warn" });
    expect(formatOperationStateLabel("cancelled")).toEqual({ label: "已取消", tone: "neutral" });

    // 已耗时格式化
    expect(formatElapsedSeconds(0)).toBe("0s");
    expect(formatElapsedSeconds(12)).toBe("12s");
    expect(formatElapsedSeconds(125)).toBe("2m 05s");
    expect(formatElapsedSeconds(135)).toBe("2m 15s");
    expect(formatElapsedSeconds(3780)).toBe("1h 03m");
  });

  it("等待中的 await_operation 自动轮询真实操作状态，展示中文名、阶段、摘要、实时已耗时及日常视图查看详情入口，终态后停止轮询", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-29T02:00:15Z"));

    const opId = "workspace-dev-env-prepare-8a2a0920abcdef1234567890abcdef12";
    const onOpenOperation = vi.fn();
    const queryMock = vi.fn()
      .mockResolvedValueOnce(createOpDetail({
        operation_id: opId,
        state: "running",
        summary: "开发环境 prepare（profile-rev-1）",
        created_at: "2026-12-29T02:00:00Z",
      }))
      .mockResolvedValueOnce(createOpDetail({
        operation_id: opId,
        state: "succeeded",
        summary: "开发环境 prepare（profile-rev-1）",
        created_at: "2026-12-29T02:00:00Z",
        updated_at: "2026-12-29T02:00:18Z",
      }));
    const hub = createOperationQueryHub(queryMock);

    render(
      <UxModeProvider>
        <ToolCallCard
          hub={hub}
          item={createToolItem({
            toolCallId: "call-await-01",
            toolName: "await_operation",
            action: "await_operation",
            displayKind: "json",
            toolStatus: "executing",
            operationId: null,
            argumentsSummary: `operation_id=${opId}`,
            ok: null,
            durationMs: null,
            createdAt: "2026-12-29T02:00:00Z",
          })}
          onOpenOperation={onOpenOperation}
        />
      </UxModeProvider>,
    );

    // 折叠行内摘要人性化显示短标签，不裸露整串长 ID
    expect(screen.getByText("准备开发环境 · 8a2a0920")).toBeInTheDocument();
    expect(screen.queryByText(`operation_id=${opId}`)).not.toBeInTheDocument();

    // 立即发起首次查询
    await act(async () => {
      await Promise.resolve();
    });
    expect(queryMock).toHaveBeenCalledTimes(1);
    expect(queryMock).toHaveBeenCalledWith(
      `/api/projects/proj-demo/operations/${encodeURIComponent(opId)}`,
    );

    expect(screen.getByText("准备开发环境")).toBeInTheDocument();
    expect(screen.getByText("后台执行中")).toBeInTheDocument();
    expect(screen.getByText("开发环境 prepare（profile-rev-1）")).toBeInTheDocument();
    expect(screen.getByText("已进行 15s")).toBeInTheDocument();

    // 推进 1 秒，实时已耗时更新
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(screen.getByText("已进行 16s")).toBeInTheDocument();

    // 日常视图下进度条右侧直接可点「查看详情」和手动刷新
    fireEvent.click(screen.getByRole("button", { name: "查看详情" }));
    expect(onOpenOperation).toHaveBeenCalledWith(opId);

    // 展开卡片后日常视图底部也直接可见「查看操作详情」
    fireEvent.click(screen.getByRole("button", { name: /等待异步操作/ }));
    const detailFootBtn = screen.getByRole("button", { name: "查看操作详情" });
    fireEvent.click(detailFootBtn);
    expect(onOpenOperation).toHaveBeenCalledTimes(2);
    expect(onOpenOperation).toHaveBeenLastCalledWith(opId);

    // 点击手动刷新按钮立即查询一次，且如果返回终态 succeeded 则停止后续轮询
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "刷新操作状态" }));
      await Promise.resolve();
    });
    expect(queryMock).toHaveBeenCalledTimes(2);
    expect(screen.getByText("已完成")).toBeInTheDocument();

    // 终态后继续推进 9 秒，不再发起任何轮询请求
    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000);
    });
    expect(queryMock).toHaveBeenCalledTimes(2);
  });

  it("操作失败与排队超 90 秒时展示清晰警示提示，且失败终态后停止轮询", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-29T02:02:00Z"));

    const opId = "workspace-dev-env-prepare-9b3c4d5e11223344";
    const queryMock = vi.fn()
      .mockResolvedValueOnce(createOpDetail({
        operation_id: opId,
        state: "queued",
        summary: "开发环境 prepare（profile-rev-1）",
        created_at: "2026-12-29T02:00:00Z",
        updated_at: null,
      }))
      .mockResolvedValueOnce(createOpDetail({
        operation_id: opId,
        state: "failed",
        code: "image_pull_failed",
        summary: "开发环境 prepare（profile-rev-1）",
        created_at: "2026-12-29T02:00:00Z",
        updated_at: "2026-12-29T02:02:03Z",
        detail: {
          observation: {
            failure_message: "拉取基础镜像超时",
          },
        },
      }));
    const hub = createOperationQueryHub(queryMock);

    const { container } = render(
      <UxModeProvider>
        <ToolCallCard
          hub={hub}
          item={createToolItem({
            toolCallId: "call-await-02",
            toolName: "await_operation",
            action: "await_operation",
            displayKind: "json",
            toolStatus: "executing",
            operationId: opId,
            argumentsSummary: `operation_id=${opId}`,
            ok: null,
            durationMs: null,
            createdAt: "2026-12-29T02:00:00Z",
          })}
          onOpenOperation={vi.fn()}
        />
      </UxModeProvider>,
    );

    await act(async () => {
      await Promise.resolve();
    });

    // 已在 queued 状态超过 90 秒（120s），展示温和黄色提示
    expect(container.querySelector(".ch-op-progress")).toHaveClass("is-warn");
    expect(screen.getByText("排队等待中")).toBeInTheDocument();
    expect(screen.getByText("已等待 2m 00s")).toBeInTheDocument();
    expect(
      screen.getByText("等待时间较长，可能正在拉取镜像、等待宿主机资源或发生阻塞，可点右侧查看详情"),
    ).toBeInTheDocument();

    // 3 秒后查询返回 failed，切换为警示态并展示具体报错原因与错误码，同时停止轮询
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
    });
    expect(queryMock).toHaveBeenCalledTimes(2);
    expect(container.querySelector(".ch-op-progress")).toHaveClass("is-danger");
    expect(screen.getByText("执行失败")).toBeInTheDocument();
    expect(
      screen.getByText(/后台操作未正常完成（.*拉取基础镜像超时.*image_pull_failed.*）/),
    ).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000);
    });
    expect(queryMock).toHaveBeenCalledTimes(2);
  });

  it("AgentThreadFeed 中 await_operation 与紧随的 waiting_external 系统等待项不重复渲染进度条或发双份轮询", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-29T02:00:10Z"));

    const opId = "workspace-dev-env-prepare-8a2a0920ff001122";
    const queryMock = vi.fn().mockResolvedValue(createOpDetail({
      operation_id: opId,
      state: "preparing",
      summary: "正在创建开发环境容器",
      created_at: "2026-12-29T02:00:00Z",
    }));
    const hub = createOperationQueryHub(queryMock);
    const onOpenOperation = vi.fn();

    const feedState = {
      ...buildInitialThreadState(null, "sess-main"),
      sessionState: "waiting_external" as const,
      items: [
        createToolItem({
          key: "tool:call-await-03",
          toolCallId: "call-await-03",
          toolName: "await_operation",
          action: "await_operation",
          displayKind: "json",
          toolStatus: "executing",
          operationId: null,
          argumentsSummary: `operation_id=${opId}`,
          ok: null,
          durationMs: null,
          createdAt: "2026-12-29T02:00:00Z",
        }),
        createToolItem({
          key: "tool:stream-tool-42",
          toolCallId: "stream-tool-42",
          toolName: "tool",
          action: null,
          displayKind: "json",
          toolStatus: "deferred",
          operationId: opId,
          summary: "agent_operation_waiting",
          argumentsSummary: null,
          ok: null,
          durationMs: null,
          createdAt: "2026-12-29T02:00:01Z",
        }),
      ],
    };

    const { container } = render(
      <UxModeProvider>
        <AgentThreadFeed
          state={feedState}
          hub={hub}
          onOpenOperation={onOpenOperation}
        />
      </UxModeProvider>,
    );

    await act(async () => {
      await Promise.resolve();
    });

    // 仅渲染一套实时进展条、仅发起一份轮询请求
    expect(container.querySelectorAll(".ch-op-progress")).toHaveLength(1);
    expect(queryMock).toHaveBeenCalledTimes(1);
    expect(screen.getByText("准备环境中")).toBeInTheDocument();
    expect(screen.getByText("正在创建开发环境容器")).toBeInTheDocument();
  });

  it("subagent-wait- 操作与查询报错静默降级均按预期处理", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-29T02:00:08Z"));

    const queryMock = vi.fn().mockRejectedValue(new HubError("operation_not_found", 404));
    const hub = createOperationQueryHub(queryMock);

    // 1. subagent-wait- 不渲染异步操作进展条，也不发轮询请求
    const { container, unmount } = render(
      <UxModeProvider>
        <ToolCallCard
          hub={hub}
          item={createToolItem({
            toolCallId: "call-sub-wait",
            toolName: "await_operation",
            action: "await_operation",
            displayKind: "json",
            toolStatus: "executing",
            operationId: "subagent-wait-12345678",
            argumentsSummary: "operation_id=subagent-wait-12345678",
            ok: null,
            durationMs: null,
          })}
          onOpenOperation={vi.fn()}
        />
      </UxModeProvider>,
    );
    expect(container.querySelector(".ch-op-progress")).toBeNull();
    expect(queryMock).not.toHaveBeenCalled();
    unmount();

    // 2. 真实操作查询报错时静默降级，仍展示中文操作名、已耗时与查看详情入口
    const opId = "build-operation-aabbccdd11223344";
    const onOpenOperation = vi.fn();
    render(
      <UxModeProvider>
        <ToolCallCard
          hub={hub}
          item={createToolItem({
            toolCallId: "call-build-wait",
            toolName: "await_operation",
            action: "await_operation",
            displayKind: "json",
            toolStatus: "executing",
            operationId: opId,
            argumentsSummary: `operation_id=${opId}`,
            ok: null,
            durationMs: null,
            createdAt: "2026-12-29T02:00:00Z",
          })}
          onOpenOperation={onOpenOperation}
        />
      </UxModeProvider>,
    );

    await act(async () => {
      await Promise.resolve();
    });

    expect(queryMock).toHaveBeenCalledTimes(1);
    expect(screen.getByText("构建容器镜像")).toBeInTheDocument();
    expect(screen.getByText("已等待 8s")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "查看详情" }));
    expect(onOpenOperation).toHaveBeenCalledWith(opId);
  });

  it("groupFeedItems 已闭合组锚定尾部 key、末尾进行中组锚定头部 key，顶部合并旧工具时保持组件稳定", () => {
    const t1 = createToolItem({ key: "tool:tc-1", toolCallId: "tc-1" });
    const t2 = createToolItem({ key: "tool:tc-2", toolCallId: "tc-2" });
    const t3 = createToolItem({ key: "tool:tc-3", toolCallId: "tc-3" });
    const reply = {
      kind: "assistant_text" as const,
      key: "step:run-1:1:assistant_text:0",
      source: "timeline" as const,
      runId: "run-1",
      text: "处理完成",
      streaming: false,
      createdAt: "2026-12-29T02:01:00Z",
    };

    // 末尾进行中组（无后续内容）使用 group-open:<first>
    const openGroups = groupFeedItems([t2, t3]);
    expect(openGroups).toHaveLength(1);
    expect(openGroups[0]).toMatchObject({
      kind: "activity_group",
      key: "group-open:tool:tc-2",
      hasFollowingContent: false,
    });

    // 已闭合组使用 group-end:<last>；在前置插入旧工具 t1 后合并为一个组，key 仍保持 group-end:tool:tc-3
    const closedBefore = groupFeedItems([t2, t3, reply]);
    const closedAfterPrepend = groupFeedItems([t1, t2, t3, reply]);
    expect(closedBefore[0]).toMatchObject({
      kind: "activity_group",
      key: "group-end:tool:tc-3",
      hasFollowingContent: true,
    });
    expect(closedAfterPrepend[0]).toMatchObject({
      kind: "activity_group",
      key: "group-end:tool:tc-3",
      hasFollowingContent: true,
    });
  });

  it("AgentThreadFeed 支持加载更早消息按钮、前置插入后补偿 scrollTop 且不误亮未读红点", async () => {
    const user = userEvent.setup();
    const onLoadOlder = vi.fn();
    const baseState = buildInitialThreadState(null, "sess-scroll");
    baseState.hasOlder = true;
    baseState.earliestTurnSeq = 51;
    baseState.lastTurnSeq = 52;
    baseState.items = [
      {
        kind: "user_message",
        key: "turn:51",
        source: "timeline",
        turnSeq: 51,
        runId: "run-1",
        inputId: null,
        text: "第 51 条消息",
        senderKind: "human",
        createdAt: "2026-12-29T01:00:00Z",
      },
      {
        kind: "assistant_text",
        key: "turn:52",
        source: "timeline",
        turnSeq: 52,
        runId: "run-1",
        text: "第 52 条回复",
        streaming: false,
        createdAt: "2026-12-29T01:00:05Z",
      },
    ];

    const { container, rerender } = render(
      <UxModeProvider>
        <AgentThreadFeed state={baseState} onLoadOlder={onLoadOlder} />
      </UxModeProvider>,
    );

    const scrollEl = container.querySelector(".ch-feed-scroll") as HTMLDivElement;
    let fakeScrollHeight = 1000;
    Object.defineProperty(scrollEl, "scrollHeight", { get: () => fakeScrollHeight, configurable: true });
    Object.defineProperty(scrollEl, "clientHeight", { get: () => 400, configurable: true });
    // 1. 离开底部但距顶 > 160px 时不自动加载，手动点击「加载更早消息」按钮触发加载
    scrollEl.scrollTop = 260;
    fireEvent.scroll(scrollEl);
    expect(onLoadOlder).not.toHaveBeenCalled();

    const loadOlderBtn = screen.getByRole("button", { name: "加载更早消息" });
    await user.click(loadOlderBtn);
    expect(onLoadOlder).toHaveBeenCalledTimes(1);

    // 2. 模拟前置插入旧消息：高度由 1000 增长到 1600，prependSeq 递增
    fakeScrollHeight = 1600;
    const nextState = {
      ...baseState,
      earliestTurnSeq: 50,
      hasOlder: true,
      prependSeq: 1,
      items: [
        {
          kind: "user_message" as const,
          key: "turn:50",
          source: "timeline" as const,
          turnSeq: 50,
          runId: "run-0",
          inputId: null,
          text: "第 50 条更早消息",
          senderKind: "human" as const,
          createdAt: "2026-12-29T00:59:00Z",
        },
        ...baseState.items,
      ],
    };

    rerender(
      <UxModeProvider>
        <AgentThreadFeed state={nextState} onLoadOlder={onLoadOlder} />
      </UxModeProvider>,
    );

    // 应按高度差同步补偿 scrollTop（260 + 600 = 860），且不误点亮未读红点
    expect(scrollEl.scrollTop).toBe(860);
    expect(container.querySelector(".ch-scroll-bottom-btn .ch-conv-dot")).toBeNull();

    // 3. 继续向上滚动到距顶 <= 160px 时自动触发加载更早历史
    scrollEl.scrollTop = 100;
    fireEvent.scroll(scrollEl);
    expect(onLoadOlder).toHaveBeenCalledTimes(2);
  });
});
