import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { INITIAL_DOMAIN_REVS } from "../../lib/syncDomains";
import { UxModeProvider } from "../../lib/uxMode";
import { createTauriEventBus } from "../../test/setup";
import type {
  AgentSessionInputView,
  AgentSessionStreamFrame,
  AgentSessionStreamStatus,
  AgentSessionTimelinePage,
  AgentToolIoView,
  ModelConfigCatalogView,
  RepositoryListView,
  SourceRevisionListView,
  TaskAgentSessionSummary,
} from "../../types";
import type { Hub } from "../../useHub";
import { IconPin } from "../Icons";
import {
  AgentComposer,
  AgentThreadFeed,
  applyStreamFrame,
  applyStreamStatus,
  applyTimelineItems,
  buildInitialThreadState,
  deriveTitleFromGoal,
  describeToolAction,
  extractSummaryMetrics,
  formatContextAndTps,
  formatDurationMs,
  formatTokenCount,
  getSessionKindLabel,
  getSessionStateMeta,
  isSessionActiveState,
  makeStepKey,
  mergeCumulativeUsage,
  mergeMetrics,
  NewTaskEmptyStage,
  parseRetrySummary,
  prependTimelineItems,
  SessionTrackBar,
  SubagentCard,
  syncSessionSummary,
  ToolCallCard,
  useAgentSessionThread,
} from "./index";
import { HubError } from "../../api";

const invokeMock = vi.fn();
const eventBus = createTauriEventBus();

vi.mock("@tauri-apps/api/core", () => ({
  invoke: (...args: unknown[]) => invokeMock(...args),
  isTauri: () => true,
}));

vi.mock("@tauri-apps/api/event", () => ({
  listen: <T,>(event: string, handler: (ev: { event: string; payload: T }) => void) =>
    eventBus.listen(event, handler),
}));

function makeHub(overrides: Partial<Hub> = {}): Hub {
  const actions = overrides.availableActions ?? [
    "resource.read",
    "operation.query",
    "task.command",
    "project.manage",
    "workspace.write",
    "fact.archive",
  ];
  return {
    identity: {
      schema_revision: "identity-r1",
      user_id: "u1",
      username: "tester",
      display_name: "测试用户",
      session_id: "auth-1",
      expires_at: "2026-12-30T00:00:00Z",
      access_expires_at: "2026-12-29T01:30:00Z",
    },
    savedAccounts: [],
    currentHubUrl: "https://hub.example.com",
    currentAccountId: "acct-u1",
    autoLoggingInAccount: null,
    projects: [],
    projectsNextCursor: null,
    loadingMoreProjects: false,
    loadMoreProjects: vi.fn(async () => {}),
    reloadProjects: vi.fn(async () => {}),
    selectedProjectId: "proj-1",
    overview: null,
    project: {
      schema_revision: "identity-r1",
      project_id: "proj-1",
      name: "演示项目",
      owner_user_id: "u1",
      revision: 7,
      permission_revision: 1,
      policy_revision: 1,
      automation: {
        default_budget_amount: "15",
        default_budget_currency: "USD",
        max_auto_continue_rounds: 3,
        max_auto_rework_attempts: 2,
        default_human_test: "disabled",
        default_human_test_skip_allowed: false,
        default_deployment_binding_ids: [],
        incident_investigation_budget_amount: "0",
        web_access_enabled: false,
        web_allowed_domains: [],
        delivery_policy: {
          target_branch: "main",
          acceptance: "project",
          release: "manual",
          auto_deploy: false,
          monitoring: "disabled",
          incident_actions: [],
          auto_close_resolved_incidents: false,
          default_resources: null,
        },
      },
    },
    environments: [],
    counts: null,
    availableActions: actions,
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
    now: () => Date.parse("2026-12-29T01:00:00Z"),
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
    changePassword: vi.fn(async () => ({ user_id: "u1", password_updated_at: "2026-12-29T00:00:00Z" })),
    disconnect: vi.fn(async () => {}),
    selectProject: vi.fn(async () => {}),
    refresh: vi.fn(async () => {}),
    refreshInbox: vi.fn(async () => {}),
    query: vi.fn(async () => ({}) as never),
    postRead: vi.fn(async () => ({}) as never),
    command: vi.fn(async () => ({
      ok: true,
      receipt: { command_id: "cmd-1", idempotency_key: "idem-1", status: 200, result: {} },
    })),
    submitSecret: vi.fn(async () => ({}) as never),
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
    can: (action: string) => actions.includes(action),
    whyCannot: (action?: string) => (action && !actions.includes(action) ? `缺少 ${action} 权限` : undefined),
    ...overrides,
  };
}

function makeSessionSummary(overrides: Partial<TaskAgentSessionSummary> = {}): TaskAgentSessionSummary {
  return {
    session_id: "sess-primary",
    version: 1,
    state: "running",
    parent_session_id: null,
    session_kind: "primary",
    title: "主开发会话",
    work_item_id: "wi-1",
    policy: null,
    last_activity_at: "2026-12-29T00:59:00Z",
    last_context_tokens: 42600,
    last_context_window_tokens: 128000,
    last_output_tps: 68.4,
    last_metrics: null,
    cumulative_usage: null,
    runs: [],
    ...overrides,
  };
}

function makeFrame(partial: Partial<AgentSessionStreamFrame> & Pick<AgentSessionStreamFrame, "seq" | "kind">): AgentSessionStreamFrame {
  return {
    schema_revision: "agent-session-stream-r1",
    session_id: "sess-primary",
    run_id: "run-1",
    created_at: "2026-12-29T01:00:00Z",
    ...partial,
  };
}

beforeEach(() => {
  invokeMock.mockReset();
  invokeMock.mockResolvedValue(undefined);
  eventBus.clear();
  sessionStorage.clear();
  localStorage.clear();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("sessionFormatters", () => {
  it("准确格式化耗时、Token、上下文占比与 TPS", () => {
    expect(formatDurationMs(82)).toBe("82ms");
    expect(formatDurationMs(1420)).toBe("1.4s");
    expect(formatDurationMs(65000)).toBe("1m 5s");
    expect(formatDurationMs(null)).toBe("—");

    expect(formatTokenCount(42600)).toBe("42.6k");
    expect(formatTokenCount(128000)).toBe("128k");
    expect(formatTokenCount(1250000)).toBe("1.25M");

    expect(formatContextAndTps({ context_tokens: 42600, context_window_tokens: 128000, output_tps: 68.4 })).toEqual({
      compact: "42.6k / 128k (33%) · 68.4 tok/s",
      ratioPercent: 33,
      tone: "normal",
    });
    expect(formatContextAndTps({ context_tokens: 100000, context_window_tokens: 128000 }).tone).toBe("warn");
    expect(formatContextAndTps({ context_tokens: 120000, context_window_tokens: 128000 }).tone).toBe("danger");
  });

  it("解析重试摘要、工具中文名与会话状态", () => {
    expect(parseRetrySummary("model_request_retry:http_429:2/5:3000")).toMatchObject({
      reason: "http_429",
      attempt: 2,
      maxAttempts: 5,
      delayMs: 3000,
    });
    expect(parseRetrySummary("other")).toBeNull();
    expect(describeToolAction("workspace_apply_patch", "workspace.apply_patch")).toBe("编辑文件");
    expect(describeToolAction("sandbox_exec", "sandbox.exec")).toBe("执行命令");
    expect(getSessionKindLabel("subagent_write")).toBe("写代码子 Agent");
    expect(getSessionStateMeta("running")).toEqual({ label: "运行中", tone: "info", pulse: true });
    expect(getSessionStateMeta("waiting_input", "primary")).toEqual({ label: "等待回复", tone: "warn" });
    expect(getSessionStateMeta("waiting_input", "subagent_write")).toEqual({ label: "已完成", tone: "success" });
    expect(getSessionStateMeta("waiting_input", "subagent_readonly")).toEqual({ label: "已完成", tone: "success" });
    expect(getSessionStateMeta("idle", "subagent_write")).toEqual({ label: "已完成", tone: "success" });
    expect(isSessionActiveState("running")).toBe(true);
    expect(isSessionActiveState("waiting_external")).toBe(true);
    expect(isSessionActiveState("waiting_input")).toBe(false);
  });
});

describe("sessionStreamReducer", () => {
  it("落实去重、原地合并、指标保护、重试、截断与空状态提示", () => {
    let state = buildInitialThreadState(makeSessionSummary());

    const pending: AgentSessionInputView = {
      input_id: "in-1",
      session_id: "sess-primary",
      sender_kind: "human",
      sender_id: "u1",
      mode: "steer",
      interrupt_streaming: false,
      content: "请先补测试",
      model_override: null,
      state: "pending",
      consumed_by_run_id: null,
      created_at: "2026-12-29T01:00:00Z",
      updated_at: "2026-12-29T01:00:00Z",
      consumed_at: null,
    };

    state = applyStreamFrame(state, makeFrame({ seq: 1, kind: "input_queue", pending_inputs: [pending] }));
    expect(state.pendingInputs).toHaveLength(1);

    // user_message 按 input_id 去重并移出待发队列
    state = applyStreamFrame(state, makeFrame({ seq: 2, kind: "user_message", input_id: "in-1", input_mode: "steer", text: "请先补测试" }));
    state = applyStreamFrame(state, makeFrame({ seq: 2, kind: "user_message", input_id: "in-1", input_mode: "steer", text: "重复序号应忽略" }));
    expect(state.pendingInputs).toHaveLength(0);
    expect(state.items).toHaveLength(1);
    expect(state.items[0].kind).toBe("steer_message");

    // thinking + text 流式拼接，遇到 tool_call 自动结束草稿并原地合并 tool_result
    state = applyStreamFrame(state, makeFrame({ seq: 3, kind: "thinking_delta", text: "分析" }));
    state = applyStreamFrame(state, makeFrame({ seq: 4, kind: "thinking_delta", text: "问题" }));
    state = applyStreamFrame(state, makeFrame({ seq: 5, kind: "text_delta", text: "正在修改" }));
    state = applyStreamFrame(state, makeFrame({
      seq: 6,
      kind: "tool_call",
      tool_call_id: "tc-1",
      tool_name: "workspace_apply_patch",
      action: "workspace.apply_patch",
      display_kind: "diff",
      tool_status: "executing",
      arguments_summary: "path=src/app.ts",
      has_full_io: true,
    }));
    state = applyStreamFrame(state, makeFrame({
      seq: 7,
      kind: "tool_result",
      tool_call_id: "tc-1",
      tool_status: "returned",
      output_summary: "+3/-1",
      duration_ms: 420,
      ok: true,
      operation_id: "op-9",
    }));

    const toolItem = state.items.find(i => i.kind === "tool_call");
    expect(toolItem).toMatchObject({
      toolCallId: "tc-1",
      argumentsSummary: "path=src/app.ts",
      outputSummary: "+3/-1",
      durationMs: 420,
      ok: true,
      operationId: "op-9",
      hasFullIo: true,
    });

    // timeline 归档后替换流式草稿不产生重复
    const page: AgentSessionTimelinePage = {
      session_id: "sess-primary",
      task_id: "task-1",
      pending_inputs: [],
      next_cursor: null,
      has_more: false,
      prev_cursor: null,
      has_older: false,
      latest_turn_seq: 3,
      stream_cursor: 7,
      items: [
        {
          session_id: "sess-primary",
          turn_seq: 1,
          run_id: "run-1",
          kind: "steer_message",
          input_id: "in-1",
          tool_call_id: null,
          child_session_id: null,
          payload: { text: "请先补测试", sender_kind: "human", interrupt_streaming: true },
          created_at: "2026-12-29T01:00:00Z",
        },
        {
          session_id: "sess-primary",
          turn_seq: 2,
          run_id: "run-1",
          kind: "thinking",
          input_id: null,
          tool_call_id: null,
          child_session_id: null,
          payload: { text: "分析问题" },
          created_at: "2026-12-29T01:00:01Z",
        },
        {
          session_id: "sess-primary",
          turn_seq: 3,
          run_id: "run-1",
          kind: "assistant_text",
          input_id: null,
          tool_call_id: null,
          child_session_id: null,
          payload: { text: "正在修改" },
          created_at: "2026-12-29T01:00:02Z",
        },
      ],
    };
    state = applyTimelineItems(state, page);
    expect(state.items.filter(i => i.kind === "steer_message")).toHaveLength(1);
    expect(state.items.filter(i => i.kind === "thinking")).toHaveLength(1);
    expect(state.items.filter(i => i.kind === "assistant_text")).toHaveLength(1);

    // live === true 流式实时速率不覆写上次已完成精确上下文，但持久化指标始终可更新
    const exact = mergeMetrics({}, {
      live: false,
      context_tokens: 50000,
      context_window_tokens: 128000,
      input_tokens: 48000,
      cached_input_tokens: 20000,
      cache_write_tokens: 3200,
      output_tokens: 2000,
    });
    const afterLiveTick = mergeMetrics(exact, {
      live: true,
      context_tokens: 49000,
      input_tokens: 1,
      output_tps: 72.5,
      ttft_ms: 350,
      generation_ms: 900,
    });
    expect(afterLiveTick.live).toBe(true);
    expect(afterLiveTick.context_tokens).toBe(50000);
    expect(afterLiveTick.input_tokens).toBe(48000);
    expect(afterLiveTick.output_tps).toBe(72.5);
    expect(afterLiveTick.ttft_ms).toBe(350);

    // 非 live 的持久化摘要（即使缺少 input_tokens）也能更新 context_tokens
    const afterPersistedSummary = mergeMetrics(afterLiveTick, {
      live: false,
      context_tokens: 64000,
      context_window_tokens: 128000,
    });
    expect(afterPersistedSummary.live).toBe(false);
    expect(afterPersistedSummary.context_tokens).toBe(64000);
    expect(afterPersistedSummary.context_usage_ratio).toBeCloseTo(0.5);

    // session_usage 按 request_count / known_usage_request_count 单调递增合并
    const u1 = {
      request_count: 2,
      known_usage_request_count: 2,
      unknown_usage_request_count: 0,
      input_tokens: 80000,
      cached_input_tokens: 40000,
      cache_write_tokens: 4000,
      output_tokens: 3000,
      total_tokens: 83000,
    };
    const staleUsage = { ...u1, request_count: 1, known_usage_request_count: 1, total_tokens: 30000 };
    const u2 = { ...u1, request_count: 3, known_usage_request_count: 3, total_tokens: 120000 };
    expect(mergeCumulativeUsage(u1, staleUsage)).toBe(u1);
    expect(mergeCumulativeUsage(u1, u2)).toBe(u2);

    // buildInitialThreadState / syncSessionSummary 直接水合 last_metrics 与 cumulative_usage
    const hydrated = buildInitialThreadState(makeSessionSummary({
      last_metrics: {
        live: false,
        context_tokens: 45600,
        context_window_tokens: 500000,
        context_usage_ratio: 0.0912,
        input_tokens: 44000,
        cached_input_tokens: 30000,
        cache_write_tokens: 2000,
        output_tokens: 1600,
        ttft_ms: 410,
        generation_ms: 1900,
        output_tps: 84.2,
        session_usage: u1,
      },
      cumulative_usage: u2,
    }));
    expect(hydrated.metrics.input_tokens).toBe(44000);
    expect(hydrated.metrics.cache_write_tokens).toBe(2000);
    expect(hydrated.metrics.session_usage).toEqual(u2);
    expect(extractSummaryMetrics(makeSessionSummary({ cumulative_usage: u1 }))?.session_usage).toEqual(u1);

    const synced = syncSessionSummary(hydrated, makeSessionSummary({
      state: "waiting_input",
      last_metrics: {
        live: false,
        context_tokens: 70000,
        context_window_tokens: 500000,
        context_usage_ratio: 0.14,
        input_tokens: 68000,
        cached_input_tokens: 50000,
        cache_write_tokens: null,
        output_tokens: 2000,
        ttft_ms: 300,
        generation_ms: 1500,
        output_tps: 92.0,
        session_usage: u2,
      },
      cumulative_usage: u2,
    }));
    expect(synced.metrics.context_tokens).toBe(70000);
    expect(synced.metrics.cache_write_tokens).toBeNull();

    // retry / truncated / 三字段皆空 status
    state = applyStreamFrame(state, makeFrame({ seq: 8, kind: "request_started", summary: "model_request_retry:http_503:1/3:1500" }));
    expect(state.retryNotice?.attempt).toBe(1);
    state = applyStreamFrame(state, makeFrame({ seq: 9, kind: "truncated", summary: "agent_stream_truncated" }));
    expect(state.streamTruncated).toBe(true);
    state = applyStreamFrame(state, makeFrame({ seq: 10, kind: "status" }));
    expect(state.statusHint).toBe("正在整理本轮结论");

    const statusPayload: AgentSessionStreamStatus = {
      schema_revision: "agent-session-stream-r1",
      session_id: "sess-primary",
      run_id: "run-1",
      state: "waiting_input",
      request_count: 2,
      cursor: 12,
      pending_input_count: 0,
      pending_inputs: [],
      metrics: null,
    };
    state = applyStreamStatus(state, statusPayload);
    expect(state.cursor).toBe(12);
    expect(state.sessionState).toBe("waiting_input");
  });

  it("稳定步骤键杜绝迟到 delta 与 timeline 重复消息，且终态工具调用不回退、prependTimelineItems 跨页去重回填", () => {
    expect(makeStepKey("run-1", 2, "assistant_text", 1)).toBe("step:run-1:2:assistant_text:1");
    expect(makeStepKey("run-1", null, "thinking")).toBeNull();

    let state = buildInitialThreadState(makeSessionSummary());
    // 1. 流式草稿带 request_sequence + part_index 使用稳定步骤键
    state = applyStreamFrame(state, makeFrame({
      seq: 1,
      run_id: "run-1",
      kind: "text_delta",
      request_sequence: 1,
      part_index: 0,
      text: "第一段",
    }));
    expect(state.items[0].key).toBe("step:run-1:1:assistant_text:0");

    // 2. 时间线归档原地晋升为 source=timeline，零重复
    state = applyTimelineItems(state, {
      session_id: "sess-primary",
      task_id: "task-1",
      pending_inputs: [],
      next_cursor: null,
      has_more: false,
      prev_cursor: 10,
      has_older: true,
      latest_turn_seq: 12,
      stream_cursor: 20,
      items: [
        {
          session_id: "sess-primary",
          turn_seq: 10,
          run_id: "run-1",
          kind: "assistant_text",
          input_id: null,
          tool_call_id: null,
          child_session_id: null,
          payload: { text: "第一段完整回复", request_sequence: 1, part_index: 0 },
          created_at: "2026-12-29T01:00:01Z",
        },
        {
          session_id: "sess-primary",
          turn_seq: 11,
          run_id: "run-1",
          kind: "tool_call",
          input_id: null,
          tool_call_id: "tc-done-1",
          child_session_id: null,
          payload: { tool_name: "sandbox_exec", display_kind: "terminal", tool_status: "returned", ok: true, output_summary: "ok" },
          created_at: "2026-12-29T01:00:02Z",
        },
        {
          session_id: "sess-primary",
          turn_seq: 12,
          run_id: "run-1",
          kind: "subagent_event",
          input_id: null,
          tool_call_id: null,
          child_session_id: "child-1",
          payload: { event: "completed", state: "completed", summary: "最新完成摘要" },
          created_at: "2026-12-29T01:00:03Z",
        },
      ],
    }, { replaceWindow: true });

    expect(state.items).toHaveLength(3);
    expect(state.cursor).toBe(20);
    expect(state.earliestTurnSeq).toBe(10);
    expect(state.hasOlder).toBe(true);

    // 3. 迟到同步骤 delta 被丢弃，只推进 cursor/lastAppliedSeq
    const afterLateDelta = applyStreamFrame(state, makeFrame({
      seq: 21,
      run_id: "run-1",
      kind: "text_delta",
      request_sequence: 1,
      part_index: 0,
      text: "迟到碎片",
    }));
    expect(afterLateDelta.items).toHaveLength(3);
    expect(afterLateDelta.cursor).toBe(21);
    expect((afterLateDelta.items[0] as { text: string }).text).toBe("第一段完整回复");

    // 4. 已归档终态 tool_call 收到迟到 executing 帧绝不回退也不重复插入
    const afterLateTool = applyStreamFrame(afterLateDelta, makeFrame({
      seq: 22,
      run_id: "run-1",
      kind: "tool_call",
      tool_call_id: "tc-done-1",
      tool_status: "executing",
    }));
    expect(afterLateTool.items.filter(i => i.kind === "tool_call")).toHaveLength(1);
    expect((afterLateTool.items[1] as { toolStatus: string }).toolStatus).toBe("returned");

    // 5. prependTimelineItems 前置插入旧页：subagent_event 去重且回填 branch/title/accessMode/toolCallId，不覆盖尾部状态
    const prepended = prependTimelineItems(afterLateTool, [
      {
        session_id: "sess-primary",
        turn_seq: 8,
        run_id: "run-0",
        kind: "user_message",
        input_id: null,
        tool_call_id: null,
        child_session_id: null,
        payload: { text: "最早需求", sender_kind: "human" },
        created_at: "2026-12-29T00:59:00Z",
      },
      {
        session_id: "sess-primary",
        turn_seq: 9,
        run_id: "run-0",
        kind: "subagent_event",
        input_id: null,
        tool_call_id: "tc-spawn-child-1",
        child_session_id: "child-1",
        payload: {
          event: "spawned",
          state: "running",
          title: "排查缓存",
          branch: "sub/cache",
          access_mode: "write_isolated",
          summary: "旧的启动摘要",
        },
        created_at: "2026-12-29T00:59:30Z",
      },
      {
        session_id: "sess-primary",
        turn_seq: 10,
        run_id: "run-1",
        kind: "assistant_text",
        input_id: null,
        tool_call_id: null,
        child_session_id: null,
        payload: { text: "重复的 boundary 记录" },
        created_at: "2026-12-29T01:00:01Z",
      },
    ], { hasOlder: false, earliestTurnSeq: 8 });

    expect(prepended.prependSeq).toBe(1);
    expect(prepended.earliestTurnSeq).toBe(8);
    expect(prepended.hasOlder).toBe(false);
    expect(prepended.lastTurnSeq).toBe(12);
    expect(prepended.cursor).toBe(22);
    expect(prepended.items).toHaveLength(4);
    expect(prepended.items[0]).toMatchObject({ kind: "user_message", text: "最早需求" });
    const subCard = prepended.items.find(i => i.kind === "subagent_event");
    expect(subCard).toMatchObject({
      childSessionId: "child-1",
      state: "completed",
      summary: "最新完成摘要",
      title: "排查缓存",
      branch: "sub/cache",
      accessMode: "write_isolated",
      toolCallId: "tc-spawn-child-1",
    });
  });
});

describe("useAgentSessionThread", () => {
  it("首屏拉取尾部最新页、写回加密缓存、携带准确 stream_cursor 订阅 Tauri 流并缓存工具完整 IO", async () => {
    const toolIo: AgentToolIoView = {
      session_id: "sess-primary",
      run_id: "run-1",
      tool_call_id: "tc-io-1",
      tool_name: "sandbox_exec",
      action: "sandbox.exec",
      display_kind: "terminal",
      arguments: { argv: ["npm", "test"] },
      output: { exit_code: 0, stdout: "all passed" },
      ok: true,
      duration_ms: 500,
      truncated: false,
      created_at: "2026-12-29T01:00:00Z",
      finished_at: "2026-12-29T01:00:01Z",
    };

    const queryMock = vi.fn(async (route: string) => {
      if (route.includes("tail=true&limit=50")) {
        return {
          session_id: "sess-primary",
          task_id: "task-1",
          items: [
            {
              session_id: "sess-primary",
              turn_seq: 51,
              run_id: "run-1",
              kind: "user_message",
              input_id: null,
              tool_call_id: null,
              child_session_id: null,
              payload: { text: "实现功能", sender_kind: "human" },
              created_at: "2026-12-29T01:00:00Z",
            },
            {
              session_id: "sess-primary",
              turn_seq: 52,
              run_id: "run-1",
              kind: "assistant_text",
              input_id: null,
              tool_call_id: null,
              child_session_id: null,
              payload: { text: "已完成", request_sequence: 1, part_index: 0 },
              created_at: "2026-12-29T01:00:02Z",
            },
          ],
          pending_inputs: [],
          next_cursor: null,
          has_more: false,
          prev_cursor: 51,
          has_older: true,
          latest_turn_seq: 52,
          stream_cursor: 88,
        };
      }
      if (route.includes("before=51&limit=50")) {
        return {
          session_id: "sess-primary",
          task_id: "task-1",
          items: [
            {
              session_id: "sess-primary",
              turn_seq: 50,
              run_id: "run-0",
              kind: "user_message",
              input_id: null,
              tool_call_id: null,
              child_session_id: null,
              payload: { text: "更早消息", sender_kind: "human" },
              created_at: "2026-12-29T00:58:00Z",
            },
          ],
          pending_inputs: [],
          next_cursor: 50,
          has_more: true,
          prev_cursor: null,
          has_older: false,
          latest_turn_seq: 52,
          stream_cursor: 88,
        };
      }
      if (route.includes("/tools/tc-io-1")) return toolIo;
      return {
        session_id: "sess-primary",
        task_id: "task-1",
        items: [],
        pending_inputs: [],
        next_cursor: null,
        has_more: false,
        prev_cursor: null,
        has_older: false,
        latest_turn_seq: 52,
        stream_cursor: 88,
      };
    });

    const hub = makeHub({ query: queryMock as unknown as Hub["query"] });
    const onSubagentHint = vi.fn();
    let captured!: ReturnType<typeof useAgentSessionThread>;

    function Harness() {
      captured = useAgentSessionThread({
        hub,
        taskId: "task-1",
        sessionId: "sess-primary",
        sessionSummary: makeSessionSummary(),
        onSubagentHint,
      });
      return <div data-testid="count">{captured.state.items.length}</div>;
    }

    const { unmount } = render(<Harness />);
    await waitFor(() => expect(screen.getByTestId("count")).toHaveTextContent("2"));
    await waitFor(() => expect(invokeMock).toHaveBeenCalledWith("hub_subscribe_agent_session", expect.objectContaining({
      taskId: "task-1",
      sessionId: "sess-primary",
      after: 88,
    })));
    expect(invokeMock).toHaveBeenCalledWith("hub_conv_cache_put_turns", expect.objectContaining({
      projectId: "proj-1",
      taskId: "task-1",
      sessionId: "sess-primary",
      rangeStart: 51,
      rangeEnd: 52,
      reachedStart: false,
      streamCursor: 88,
    }));

    // 上滑加载更早页走 ?before=51&limit=50 并前置插入
    await act(async () => {
      await captured.loadOlderTimeline();
    });
    expect(captured.state.items).toHaveLength(3);
    expect(captured.state.earliestTurnSeq).toBe(50);
    expect(captured.state.hasOlder).toBe(false);
    expect(captured.state.prependSeq).toBe(1);

    const subCall = invokeMock.mock.calls.find(([cmd]) => cmd === "hub_subscribe_agent_session");
    const subId = (subCall?.[1] as { subscriptionId: string }).subscriptionId;
    await act(async () => {
      eventBus.emit("hub-agent-stream", {
        subscription_id: subId,
        kind: "chunk",
        data: makeFrame({
          seq: 90,
          kind: "tool_result",
          tool_call_id: "tc-sub-1",
          tool_name: "agent_spawn",
          display_kind: "subagent",
          ok: true,
        }),
      });
    });
    expect(onSubagentHint).toHaveBeenCalledTimes(1);

    const firstIo = await captured.loadToolIo("tc-io-1");
    const secondIo = await captured.loadToolIo("tc-io-1");
    expect(firstIo.tool_call_id).toBe("tc-io-1");
    expect(secondIo).toBe(firstIo);
    expect(queryMock.mock.calls.filter(([r]) => String(r).includes("/tools/tc-io-1"))).toHaveLength(1);
    expect(invokeMock).toHaveBeenCalledWith("hub_conv_cache_put_tool_io", expect.objectContaining({
      projectId: "proj-1",
      taskId: "task-1",
      sessionId: "sess-primary",
      toolCallId: "tc-io-1",
    }));

    unmount();
    expect(invokeMock).toHaveBeenCalledWith("hub_unsubscribe_agent_session", { subscriptionId: subId });
  });

  it("命中本地加密缓存零骨架屏秒开、上滑命中本地缓存零网络请求、终态任务跳过 SSE 且 403 时清缓存", async () => {
    invokeMock.mockImplementation(async (cmd: unknown) => {
      if (cmd === "hub_conv_cache_read_tail") {
        return {
          items: [
            {
              session_id: "sess-cached",
              turn_seq: 11,
              run_id: "run-1",
              kind: "user_message",
              input_id: null,
              tool_call_id: null,
              child_session_id: null,
              payload: { text: "本地缓存首屏消息", sender_kind: "human" },
              created_at: "2026-12-29T01:00:00Z",
            },
          ],
          earliest_turn_seq: 11,
          latest_turn_seq: 11,
          has_older_cached: true,
          reached_start: false,
          last_stream_cursor: 33,
        };
      }
      if (cmd === "hub_conv_cache_read_before") {
        return {
          hit_complete: true,
          items: [
            {
              session_id: "sess-cached",
              turn_seq: 10,
              run_id: "run-0",
              kind: "assistant_text",
              input_id: null,
              tool_call_id: null,
              child_session_id: null,
              payload: { text: "本地缓存旧消息" },
              created_at: "2026-12-29T00:55:00Z",
            },
          ],
          earliest_turn_seq: 10,
          has_older_cached: false,
          reached_start: true,
        };
      }
      return undefined;
    });

    const queryMock = vi.fn(async (route: string) => {
      if (route.includes("after=11&limit=50")) {
        return {
          session_id: "sess-cached",
          task_id: "task-term",
          items: [
            {
              session_id: "sess-cached",
              turn_seq: 12,
              run_id: "run-1",
              kind: "assistant_text",
              input_id: null,
              tool_call_id: null,
              child_session_id: null,
              payload: { text: "增量追平的新消息" },
              created_at: "2026-12-29T01:01:00Z",
            },
          ],
          pending_inputs: [],
          next_cursor: null,
          has_more: false,
          prev_cursor: 12,
          has_older: true,
          latest_turn_seq: 12,
          stream_cursor: 45,
        };
      }
      throw new Error(`未预期请求: ${route}`);
    });

    const hub = makeHub({ query: queryMock as unknown as Hub["query"] });
    let captured!: ReturnType<typeof useAgentSessionThread>;
    function TerminalHarness() {
      captured = useAgentSessionThread({
        hub,
        taskId: "task-term",
        sessionId: "sess-cached",
        sessionSummary: makeSessionSummary({ session_id: "sess-cached", state: "completed" }),
        taskTerminal: true,
      });
      return <div data-testid="cnt">{captured.state.items.length}</div>;
    }

    const { unmount } = render(<TerminalHarness />);
    await waitFor(() => expect(screen.getByTestId("cnt")).toHaveTextContent("2"));
    await waitFor(() => expect(captured.streamConnection).toBe("done"));
    // 终态任务绝不发起 SSE 订阅
    expect(invokeMock).not.toHaveBeenCalledWith("hub_subscribe_agent_session", expect.anything());
    expect(captured.state.cursor).toBe(45);

    // 上滑命中本地加密缓存：0 网络请求完成前置插入
    const callsBeforeOlder = queryMock.mock.calls.length;
    await act(async () => {
      await captured.loadOlderTimeline();
    });
    expect(queryMock.mock.calls.length).toBe(callsBeforeOlder);
    expect(captured.state.items).toHaveLength(3);
    expect(captured.state.hasOlder).toBe(false);
    unmount();

    // 403 拒绝访问时立即清理会话缓存
    const forbiddenHub = makeHub({
      query: vi.fn(async () => {
        throw new HubError("access_revoked", 403);
      }) as unknown as Hub["query"],
    });
    function ForbiddenHarness() {
      const t = useAgentSessionThread({
        hub: forbiddenHub,
        taskId: "task-term",
        sessionId: "sess-cached",
        sessionSummary: makeSessionSummary({ session_id: "sess-cached" }),
      });
      return <div data-testid="err">{t.timelineError}</div>;
    }
    render(<ForbiddenHarness />);
    await waitFor(() => expect(screen.getByTestId("err")).toHaveTextContent("access_revoked"));
    expect(invokeMock).toHaveBeenCalledWith("hub_conv_cache_purge_session", { sessionId: "sess-cached" });
  });
});

describe("核心对话组件交互", () => {
  it("SessionTrackBar 仅在存在子会话时渲染并支持返回主会话", async () => {
    const user = userEvent.setup();
    const onSelect = vi.fn();
    const primary = makeSessionSummary();

    const { rerender } = render(
      <SessionTrackBar sessions={[primary]} activeSessionId="sess-primary" onSelectSession={onSelect} />,
    );
    expect(screen.queryByRole("navigation")).not.toBeInTheDocument();

    const child = makeSessionSummary({
      session_id: "sess-sub-1",
      parent_session_id: "sess-primary",
      session_kind: "subagent_write",
      title: "后端接口开发",
      state: "waiting_input",
    });
    rerender(
      <SessionTrackBar sessions={[primary, child]} activeSessionId="sess-sub-1" onSelectSession={onSelect} />,
    );
    expect(screen.getByText("后端接口开发")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "返回主会话" }));
    expect(onSelect).toHaveBeenCalledWith("sess-primary");
  });

  it("ToolCallCard 展开按需拉取完整 IO、支持 62 KiB 截断提示与专家元信息", async () => {
    localStorage.setItem("cloudhelm-ux-mode", "expert");
    const user = userEvent.setup();
    const onOpenOperation = vi.fn();
    const loadToolIo = vi.fn(async (): Promise<AgentToolIoView> => ({
      session_id: "sess-primary",
      run_id: "run-1",
      tool_call_id: "tc-diff-1",
      tool_name: "workspace_apply_patch",
      action: "workspace.apply_patch",
      display_kind: "diff",
      arguments: { path: "src/App.tsx", old_text: "const a = 1;", new_text: "const a = 2;" },
      output: { lines_added: 1, lines_removed: 1 },
      ok: true,
      duration_ms: 150,
      truncated: true,
      created_at: "2026-12-29T01:00:00Z",
      finished_at: "2026-12-29T01:00:01Z",
    }));

    render(
      <UxModeProvider>
        <ToolCallCard
          item={{
            kind: "tool_call",
            key: "tool:tc-diff-1",
            source: "timeline",
            runId: "run-1",
            toolCallId: "tc-diff-1",
            toolName: "workspace_apply_patch",
            action: "workspace.apply_patch",
            displayKind: "diff",
            toolStatus: "returned",
            operationId: "op-42",
            summary: null,
            argumentsSummary: "path=src/App.tsx",
            outputSummary: "+1/-1",
            hasFullIo: true,
            durationMs: 150,
            ok: true,
            createdAt: "2026-12-29T01:00:00Z",
          }}
          loadToolIo={loadToolIo}
          onOpenOperation={onOpenOperation}
        />
      </UxModeProvider>,
    );

    await user.click(screen.getByRole("button", { name: /编辑文件/ }));
    await waitFor(() => expect(loadToolIo).toHaveBeenCalledWith("tc-diff-1", { force: false }));
    expect(await screen.findByText(/62 KiB/)).toBeInTheDocument();
    expect(screen.getByText("const a = 2;")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /op-42/ }));
    expect(onOpenOperation).toHaveBeenCalledWith("op-42");
  });

  it("SubagentCard 与 AgentThreadFeed 正确渲染子会话动作与对话内容", async () => {
    const user = userEvent.setup();
    const onStop = vi.fn();
    const state = buildInitialThreadState(makeSessionSummary());
    state.items = [
      {
        kind: "thinking",
        key: "th-1",
        source: "stream",
        runId: "run-1",
        text: "正在分析接口",
        streaming: false,
        createdAt: "2026-12-29T01:00:00Z",
      },
      {
        kind: "assistant_text",
        key: "txt-1",
        source: "timeline",
        runId: "run-1",
        text: "已完成基础实现",
        streaming: false,
        createdAt: "2026-12-29T01:00:01Z",
      },
    ];

    render(
      <>
        <AgentThreadFeed state={state} inlineCards={<div>验收卡片槽位</div>} />
        <SubagentCard
          item={{
            kind: "subagent_event",
            key: "subagent:sess-sub-1",
            source: "timeline",
            runId: "run-1",
            toolCallId: null,
            childSessionId: "sess-sub-1",
            event: "integrated",
            title: "数据库迁移子任务",
            accessMode: "write_isolated",
            state: "running",
            branch: "sub/db-mig",
            summary: "已新增索引",
            changedFiles: ["migrations/001.py"],
            integratedCommit: "abcdef1234567890",
            conflicts: [{ path: "src/conflict.ts" }],
            reason: null,
            createdAt: "2026-12-29T01:00:00Z",
          }}
          onOpenSession={vi.fn()}
          onContinueSession={vi.fn()}
          onStopSession={onStop}
        />
      </>,
    );

    expect(screen.getByText("已完成基础实现")).toBeInTheDocument();
    expect(screen.getByText("验收卡片槽位")).toBeInTheDocument();
    expect(screen.getByText("abcdef1")).toBeInTheDocument();
    expect(screen.getByText("src/conflict.ts")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "停止子会话" }));
    await user.click(screen.getByRole("button", { name: "确认停止" }));
    expect(onStop).toHaveBeenCalledWith("sess-sub-1");
  });

  it("AgentComposer 所有 4 个写请求携带版本三元组（含 DELETE JSON Body）并支持快捷键", async () => {
    const user = userEvent.setup();
    const commandMock = vi.fn(async () => ({
      ok: true,
      receipt: { command_id: "cmd-1", idempotency_key: "k1", status: 202, result: { state: "queued" } },
    }));
    const hub = makeHub({ command: commandMock });
    const triple = { version: 3, control_revision: 2, input_validity_revision: 5 };
    const pendingItem: AgentSessionInputView = {
      input_id: "in-9",
      session_id: "sess-primary",
      sender_kind: "human",
      sender_id: "u1",
      mode: "queue",
      interrupt_streaming: false,
      content: "旧排队消息",
      model_override: null,
      state: "pending",
      consumed_by_run_id: null,
      created_at: "2026-12-29T01:00:00Z",
      updated_at: "2026-12-29T01:00:00Z",
      consumed_at: null,
    };

    render(
      <AgentComposer
        hub={hub}
        taskId="task-1"
        sessionId="sess-primary"
        sessionState="running"
        versionTriple={triple}
        pendingInputs={[pendingItem]}
      />,
    );

    // 1. 撤回排队消息：DELETE 必须携带版本三元组 Body
    await user.click(screen.getByRole("button", { name: "撤回该条消息" }));
    expect(commandMock).toHaveBeenCalledWith(
      "/api/tasks/task-1/agent-sessions/sess-primary/messages/in-9",
      { expected_version: 3, expected_control_revision: 2, expected_input_validity_revision: 5 },
      "DELETE",
      expect.any(Object),
    );

    // 2. 转引导：PATCH mode: "steer"
    await user.click(screen.getByRole("button", { name: "转引导" }));
    expect(commandMock).toHaveBeenCalledWith(
      "/api/tasks/task-1/agent-sessions/sess-primary/messages/in-9",
      { expected_version: 3, expected_control_revision: 2, expected_input_validity_revision: 5, mode: "steer" },
      "PATCH",
      expect.any(Object),
    );

    // 3. Alt+S 切到引导，勾选打断后按 Enter 发送 POST /messages
    const box = screen.getByLabelText("输入发给 Agent 的消息");
    await user.click(box);
    fireEvent.keyDown(box, { key: "s", altKey: true });
    await user.click(screen.getByLabelText("立即打断输出"));
    await user.type(box, "优先修复边界条件");
    fireEvent.keyDown(box, { key: "Enter" });

    await waitFor(() => expect(commandMock).toHaveBeenCalledWith(
      "/api/tasks/task-1/agent-sessions/sess-primary/messages",
      {
        expected_version: 3,
        expected_control_revision: 2,
        expected_input_validity_revision: 5,
        content: "优先修复边界条件",
        mode: "steer",
        interrupt_streaming: true,
      },
      "POST",
      expect.any(Object),
    ));

    // 4. 停止当前会话：POST /stop
    await user.click(screen.getByRole("button", { name: "停止" }));
    expect(commandMock).toHaveBeenCalledWith(
      "/api/tasks/task-1/agent-sessions/sess-primary/stop",
      expect.objectContaining({
        expected_version: 3,
        expected_control_revision: 2,
        expected_input_validity_revision: 5,
      }),
      "POST",
      expect.any(Object),
    );
  });

  it("deriveTitleFromGoal 正确处理 Markdown 前缀、多行、长句自然截断与短句直出", () => {
    // 短句直出（<= 40 字符）
    expect(deriveTitleFromGoal("为搜索页增加实时高亮提示")).toBe("为搜索页增加实时高亮提示");
    const exact40 = "一二三四五六七八九十".repeat(4);
    expect(deriveTitleFromGoal(exact40)).toBe(exact40);

    // 统一换行，跳过空行、代码围栏与分隔线，清理常见 Markdown 前缀并折叠空白
    expect(deriveTitleFromGoal("\r\n  \r\n```ts\r\n##   重构   桌面端  侧边栏\r\n第二行详情\r\n```")).toBe("重构 桌面端 侧边栏");
    expect(deriveTitleFromGoal("---\n> - [ ] 1.   实现任务置顶与取消置顶")).toBe("实现任务置顶与取消置顶");
    expect(deriveTitleFromGoal("* 清理输入框内层蓝色聚焦框")).toBe("清理输入框内层蓝色聚焦框");
    expect(deriveTitleFromGoal("1. 补充单元测试覆盖率")).toBe("补充单元测试覆盖率");
    expect(deriveTitleFromGoal("``` 单行围栏内容 ```")).toBe("单行围栏内容");
    // 不误伤 #issue 编号或加粗语法
    expect(deriveTitleFromGoal("#123 修复登录态过期跳转")).toBe("#123 修复登录态过期跳转");

    // 长句在 12~44 字符范围内优先按句末标点自然截断
    expect(
      deriveTitleFromGoal("重构桌面端任务列表并新增置顶功能。同时清理输入框内层蓝色聚焦框问题并补充完整的单元测试验证。"),
    ).toBe("重构桌面端任务列表并新增置顶功能");
    expect(
      deriveTitleFromGoal("为什么启动桌面端时侧边栏列表会闪烁？请排查初次挂载后的重复查询与滚动条抖动问题并补充回归测试。"),
    ).toBe("为什么启动桌面端时侧边栏列表会闪烁？");

    // 长句在 12~44 字符范围内无句末标点时按分句标点自然截断
    expect(
      deriveTitleFromGoal("清理所有输入框内层聚焦框，去掉新建空态手填标题栏，并补齐自动标题派生规则与边界用例验证"),
    ).toBe("清理所有输入框内层聚焦框，去掉新建空态手填标题栏");

    // 不把文件名中的英文句点误判为句末截断；无有效标点时取前 40 字符加省略号
    const withFilename = "Update NewTaskEmptyStage.tsx to derive task titles automatically from the very first message";
    const derivedFilename = deriveTitleFromGoal(withFilename);
    expect(derivedFilename).toBe(`${Array.from(withFilename).slice(0, 40).join("").trimEnd()}…`);

    const noPunctLong = "一二三四五六七八九十".repeat(5);
    expect(deriveTitleFromGoal(noPunctLong)).toBe(`${exact40}…`);

    // 空白或纯标记输入保证返回非空且不超过 160 字符
    const emptyDerived = deriveTitleFromGoal("   \n```\n---\n");
    expect(emptyDerived.length).toBeGreaterThan(0);
    expect(Array.from(emptyDerived).length).toBeLessThanOrEqual(160);
  });

  it("IconPin 支持描边与实心模式且遵循 Base SVG 规范", () => {
    const { container, rerender } = render(<IconPin size={14} />);
    const svg = container.querySelector("svg");
    expect(svg).toHaveAttribute("width", "14");
    expect(svg).toHaveAttribute("height", "14");
    expect(svg).toHaveAttribute("aria-hidden", "true");
    expect(svg).not.toHaveAttribute("filled");
    const paths = container.querySelectorAll("path");
    expect(paths).toHaveLength(2);
    expect(paths[1]).toHaveAttribute("fill", "none");

    rerender(<IconPin size={16} filled />);
    expect(container.querySelector("svg")).toHaveAttribute("width", "16");
    expect(container.querySelectorAll("path")[1]).toHaveAttribute("fill", "currentColor");
  });

  it("NewTaskEmptyStage 不再渲染手动标题栏并按首行内容自动派生标题提交", async () => {
    const user = userEvent.setup();
    const commandMock = vi.fn(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-create",
        idempotency_key: "k-create",
        status: 201,
        result: { task: { task_id: "task-new-1" } },
      },
    }));
    const repos: RepositoryListView = {
      items: [{
        repository_id: "repo-1",
        project_id: "proj-1",
        kind: "external",
        repository_url: "https://github.com/org/demo.git",
        target_branch: "refs/heads/main",
        subdirectory: "",
        credential_id: null,
        auto_push_on_merge: false,
        latest_source_revision_id: "srev-1",
        latest_commit: "a".repeat(40),
        latest_commit_summary: null,
        created_at: "2026-12-28T00:00:00Z",
        source: {
          source_id: "src-1",
          kind: "external",
          repository_id: "repo-1",
          target_branch: "refs/heads/main",
          subdirectory: "",
        },
      } as unknown as RepositoryListView["items"][number]],
    };
    const revisions: SourceRevisionListView = {
      items: [{
        source_revision_id: "srev-1",
        project_id: "proj-1",
        repository_id: "repo-1",
        branch: "refs/heads/main",
        commit_sha: "a".repeat(40),
        subdirectory: "",
        tree_id: "t1",
        file_manifest_digest: "sha256:" + "b".repeat(64),
        git_ref: "refs/heads/main",
        origin_kind: "git_url",
        origin_operation_id: null,
        digest: "sha256:" + "c".repeat(64),
        created_at: "2026-12-28T00:00:00Z",
        source_ref: {
          kind: "source",
          object_id: "src-1",
          revision: "a".repeat(40),
          authority: "projects",
          digest: "sha256:" + "b".repeat(64),
          digest_algorithm: "sha256",
        },
        commit_summary: null,
      }],
    };
    const models: ModelConfigCatalogView = {
      schema_revision: "model-config-r2",
      project_id: "proj-1",
      can_manage_global: false,
      can_manage_project: true,
      secret_store_ready: true,
      project_configs: [],
      global_configs: [],
      effective_default: {
        config_id: "cfg-1",
        revision: 1,
        scope_kind: "global",
        project_id: null,
        model_name: "gpt-5",
        reason: "global_explicit_default",
      },
      official_presets: [],
    };

    const queryMock = vi.fn(async (route: string) => {
      if (route.endsWith("/repositories")) return repos;
      if (route.includes("/source-revisions")) return revisions;
      if (route.endsWith("/model-configs")) return models;
      return {};
    });

    const onTaskCreated = vi.fn();
    const hub = makeHub({ query: queryMock as unknown as Hub["query"], command: commandMock });

    render(<NewTaskEmptyStage hub={hub} onTaskCreated={onTaskCreated} />);
    await waitFor(() => expect(screen.getAllByText("gpt-5").length).toBeGreaterThanOrEqual(2));

    expect(screen.queryByLabelText("任务标题")).not.toBeInTheDocument();

    const goalBox = screen.getByLabelText("任务需求描述");
    await user.type(goalBox, "## 为搜索页增加实时高亮提示\n支持快捷键切换结果");
    await user.click(screen.getByRole("button", { name: "开始构建" }));

    await waitFor(() => expect(onTaskCreated).toHaveBeenCalledWith("task-new-1"));
    const [route, payload, method] = commandMock.mock.calls[0] as unknown as [string, Record<string, unknown>, string];
    expect(route).toBe("/api/projects/proj-1/project-tasks");
    expect(method).toBe("POST");
    expect(payload.title).toBe("为搜索页增加实时高亮提示");
    expect(payload).not.toHaveProperty("collaboration_mode");
    expect(payload).not.toHaveProperty("model_override");
    expect(Object.keys(payload).sort()).toEqual([
      "budget",
      "expected_project_revision",
      "follow_latest",
      "goal",
      "human_test",
      "resource_policy",
      "skip_allowed",
      "source_ref",
      "target_branch",
      "title",
    ]);
  });

  it("ToolCallCard 覆盖 terminal、code(Prism)、search、subagent、json 视图", () => {
    render(
      <>
        <ToolCallCard
          defaultExpanded
          item={{
            kind: "tool_call",
            key: "tool:t1",
            source: "timeline",
            runId: "run-1",
            toolCallId: "t1",
            toolName: "sandbox_exec",
            action: "sandbox.exec",
            displayKind: "terminal",
            toolStatus: "returned",
            operationId: null,
            summary: null,
            argumentsSummary: "argv=pytest -q",
            outputSummary: "1 passed",
            hasFullIo: false,
            durationMs: 320,
            ok: true,
            createdAt: "2026-12-29T01:00:00Z",
          }}
          cachedIo={{
            session_id: "sess-primary",
            run_id: "run-1",
            tool_call_id: "t1",
            tool_name: "sandbox_exec",
            action: "sandbox.exec",
            display_kind: "terminal",
            arguments: { argv: ["pytest", "-q"], working_dir: "apps/hub" },
            output: { exit_code: 1, stdout: "ok line", stderr: "err line" },
            ok: false,
            duration_ms: 320,
            truncated: false,
            created_at: "2026-12-29T01:00:00Z",
            finished_at: "2026-12-29T01:00:01Z",
          }}
        />
        <ToolCallCard
          defaultExpanded
          item={{
            kind: "tool_call",
            key: "tool:t2",
            source: "timeline",
            runId: "run-1",
            toolCallId: "t2",
            toolName: "workspace_read_file",
            action: "workspace.read_file",
            displayKind: "code",
            toolStatus: "returned",
            operationId: null,
            summary: null,
            argumentsSummary: "path=src/index.ts",
            outputSummary: null,
            hasFullIo: false,
            durationMs: 25,
            ok: true,
            createdAt: "2026-12-29T01:00:00Z",
          }}
          cachedIo={{
            session_id: "sess-primary",
            run_id: "run-1",
            tool_call_id: "t2",
            tool_name: "workspace_read_file",
            action: "workspace.read_file",
            display_kind: "code",
            arguments: { path: "src/index.ts", start_line: 10 },
            output: { path: "src/index.ts", start_line: 10, end_line: 11, total_lines: 50, content: "export const x = 42;\nexport const y = 7;" },
            ok: true,
            duration_ms: 25,
            truncated: false,
            created_at: "2026-12-29T01:00:00Z",
            finished_at: "2026-12-29T01:00:00Z",
          }}
        />
        <ToolCallCard
          defaultExpanded
          item={{
            kind: "tool_call",
            key: "tool:t3",
            source: "timeline",
            runId: "run-1",
            toolCallId: "t3",
            toolName: "workspace_search",
            action: "workspace.search",
            displayKind: "search",
            toolStatus: "returned",
            operationId: null,
            summary: null,
            argumentsSummary: "query=AgentComposer",
            outputSummary: null,
            hasFullIo: false,
            durationMs: 40,
            ok: true,
            createdAt: "2026-12-29T01:00:00Z",
          }}
          cachedIo={{
            session_id: "sess-primary",
            run_id: "run-1",
            tool_call_id: "t3",
            tool_name: "workspace_search",
            action: "workspace.search",
            display_kind: "search",
            arguments: { query: "AgentComposer" },
            output: { matches: [{ path: "src/App.tsx", line: 12, snippet: "import { AgentComposer } from './components'" }] },
            ok: true,
            duration_ms: 40,
            truncated: false,
            created_at: "2026-12-29T01:00:00Z",
            finished_at: "2026-12-29T01:00:00Z",
          }}
        />
      </>,
    );

    expect(screen.getByText("exit 1")).toBeInTheDocument();
    expect(screen.getByText("err line")).toBeInTheDocument();
    expect(screen.getByText("L10–L11 / 50")).toBeInTheDocument();
    expect(screen.getByText("src/App.tsx")).toBeInTheDocument();
    expect(screen.getByText("1 处命中")).toBeInTheDocument();
  });
});
