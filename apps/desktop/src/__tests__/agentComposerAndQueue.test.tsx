import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  AgentComposer,
  formatContextAndTps,
  type TaskVersionTriple,
} from "../components/agent-conversation";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import type {
  AgentSessionInputView,
  AgentSessionMetrics,
  ModelConfigCatalogView,
  TaskAgentPolicySummary,
} from "../types";
import type { Hub } from "../useHub";

const VERSION_TRIPLE: TaskVersionTriple = {
  version: 7,
  control_revision: 3,
  input_validity_revision: 2,
};

const EXPECTED_VERSION_BODY = {
  expected_version: 7,
  expected_control_revision: 3,
  expected_input_validity_revision: 2,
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
    command: vi.fn(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-01",
        idempotency_key: "idem-01",
        status: 202,
        result: { state: "queued" },
      },
    })),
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

function createSamplePolicy(): TaskAgentPolicySummary {
  return {
    role: "developer",
    model_config_id: "cfg-main",
    model_config_revision: "1",
    model_name: "gpt-5.4",
    api_protocol: "openai_responses",
    pricing_basis: "free",
    pricing_currency: "USD",
    reasoning_effort: "medium",
    service_tier: null,
    max_output_tokens: 16384,
  };
}

function createSampleCatalog(): ModelConfigCatalogView {
  return {
    schema_revision: "model-config-r2",
    project_id: "proj-demo",
    can_manage_global: true,
    can_manage_project: true,
    secret_store_ready: true,
    project_configs: [
      {
        config_id: "cfg-main",
        revision: 1,
        scope_kind: "project",
        project_id: "proj-demo",
        display_name: "主力 OpenAI",
        api_protocol: "openai_responses",
        base_url: "https://api.openai.example/v1",
        auth_mode: "secret_store",
        has_secret: true,
        secret_version_id: "sec-1",
        key_hint: "sk-***11",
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
              basis: "free",
              currency: "USD",
              token_unit: 1000000,
              short: null,
              long_context_threshold_tokens: null,
              long: null,
              missing_cache_policy: "strict",
              service_tier_multipliers: {},
            },
          },
        ],
        default_model_name: "gpt-5.4",
        price_revision: "r1",
        enabled: true,
        is_scope_default: true,
        is_effective_default: true,
        created_at: "2026-12-29T01:00:00Z",
      },
    ],
    global_configs: [
      {
        config_id: "cfg-claude",
        revision: 1,
        scope_kind: "global",
        project_id: null,
        display_name: "深度 Claude",
        api_protocol: "anthropic_messages",
        base_url: "https://api.anthropic.example/v1",
        auth_mode: "secret_store",
        has_secret: true,
        secret_version_id: "sec-2",
        key_hint: "sk-***22",
        request_options: {
          send_openai_store: false,
          service_tier: null,
          reasoning_effort: "high",
          temperature: null,
          extra_headers: {},
        },
        models: [
          {
            model_id: "claude-sonnet-4-5",
            display_name: "Claude Sonnet 4.5",
            context_window_tokens: 200000,
            max_output_tokens: 8192,
            response_model_match: "exact",
            default_reasoning_effort: "high",
            default_service_tier: null,
            pricing: {
              basis: "free",
              currency: "USD",
              token_unit: 1000000,
              short: null,
              long_context_threshold_tokens: null,
              long: null,
              missing_cache_policy: "strict",
              service_tier_multipliers: {},
            },
          },
        ],
        default_model_name: "claude-sonnet-4-5",
        price_revision: "r1",
        enabled: true,
        is_scope_default: false,
        is_effective_default: false,
        created_at: "2026-12-29T01:00:00Z",
      },
    ],
    effective_default: {
      scope_kind: "project",
      project_id: "proj-demo",
      config_id: "cfg-main",
      revision: 1,
      model_name: "gpt-5.4",
      reason: "project_explicit_default",
    },
    official_presets: [],
  };
}

function createPendingInput(overrides: Partial<AgentSessionInputView> = {}): AgentSessionInputView {
  return {
    input_id: "inp-01",
    session_id: "sess-01",
    sender_kind: "human",
    sender_id: "user-linqing",
    mode: "queue",
    interrupt_streaming: false,
    content: "顺便补齐健康检查单元测试",
    model_override: null,
    state: "pending",
    consumed_by_run_id: null,
    created_at: "2026-12-29T02:00:00Z",
    updated_at: "2026-12-29T02:00:00Z",
    consumed_at: null,
    ...overrides,
  };
}

describe("AgentComposer、ComposerQueueStrip 与 ComposerModelPopover", () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  afterEach(() => {
    sessionStorage.clear();
  });

  it("空闲态发送续聊消息调用 POST .../messages 并携带版本三元组，未修改模型时不传冗余 model_override", async () => {
    const user = userEvent.setup();
    const command = vi.fn<Hub["command"]>(async () => ({ ok: true }));
    const onAfterWrite = vi.fn();
    const hub = createMockHub({ command });

    render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="idle"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        modelCatalog={createSampleCatalog()}
        sessionPolicy={createSamplePolicy()}
        onAfterWrite={onAfterWrite}
      />,
    );

    const textarea = screen.getByLabelText("输入发给 Agent 的消息");
    const sendBtn = screen.getByRole("button", { name: "发送" });
    expect(sendBtn).toBeDisabled();
    expect(screen.queryByRole("button", { name: "停止" })).not.toBeInTheDocument();

    await user.type(textarea, "  请补充失败重试边界用例  ");
    expect(sendBtn).toBeEnabled();
    await user.click(sendBtn);

    expect(command).toHaveBeenCalledTimes(1);
    expect(command).toHaveBeenCalledWith(
      "/api/tasks/task-01/agent-sessions/sess-01/messages",
      {
        ...EXPECTED_VERSION_BODY,
        content: "请补充失败重试边界用例",
        mode: "queue",
        interrupt_streaming: false,
      },
      "POST",
      { lockKey: "session:sess-01:send", suppressErrorToast: true },
    );

    const sentBody = command.mock.calls[0]?.[1];
    expect(sentBody).not.toHaveProperty("model_override");
    expect(onAfterWrite).toHaveBeenCalledTimes(1);
    expect(textarea).toHaveValue("");
  });

  it("切选模型与推理强度后下次发送携带 model_override，点击「恢复默认」后不再传覆盖字段", async () => {
    const user = userEvent.setup();
    const command = vi.fn<Hub["command"]>(async () => ({ ok: true }));
    const hub = createMockHub({ command });

    render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="idle"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        modelCatalog={createSampleCatalog()}
        sessionPolicy={createSamplePolicy()}
      />,
    );

    // 打开模型参数浮层
    const chipBtn = screen.getByTitle("切选后续请求的模型与推理参数");
    expect(chipBtn).toHaveTextContent("gpt-5.4 · medium");
    await user.click(chipBtn);

    const dialog = screen.getByRole("dialog", { name: "模型与推理参数覆盖" });
    const modelSelect = within(dialog).getByLabelText("模型");
    const effortSelect = within(dialog).getByLabelText("推理强度");
    const tierSelect = within(dialog).getByLabelText("服务档位");

    // OpenAI Responses 协议下可见 ultrafast
    expect(within(tierSelect).getByRole("option", { name: /ultrafast/ })).toBeInTheDocument();

    await user.selectOptions(modelSelect, "cfg-claude::claude-sonnet-4-5");
    // 切到 Anthropic 协议后 ultrafast 选项被过滤
    expect(within(tierSelect).queryByRole("option", { name: /ultrafast/ })).not.toBeInTheDocument();

    await user.selectOptions(effortSelect, "xhigh");
    await user.selectOptions(tierSelect, "priority");

    expect(chipBtn).toHaveClass("is-modified");
    expect(chipBtn).toHaveTextContent("claude-sonnet-4-5 · xhigh");

    const textarea = screen.getByLabelText("输入发给 Agent 的消息");
    await user.type(textarea, "改用深度推理分析架构差异");
    await user.click(screen.getByRole("button", { name: "发送" }));

    expect(command).toHaveBeenCalledWith(
      "/api/tasks/task-01/agent-sessions/sess-01/messages",
      {
        ...EXPECTED_VERSION_BODY,
        content: "改用深度推理分析架构差异",
        mode: "queue",
        interrupt_streaming: false,
        model_override: {
          model_config_id: "cfg-claude",
          model_name: "claude-sonnet-4-5",
          reasoning_effort: "xhigh",
          service_tier: "priority",
          max_output_tokens: null,
        },
      },
      "POST",
      expect.any(Object),
    );

    // 重新打开参数浮层并点击恢复默认，再次发送时不再携带 model_override
    await user.click(chipBtn);
    const reopenedDialog = screen.getByRole("dialog", { name: "模型与推理参数覆盖" });
    await user.click(within(reopenedDialog).getByRole("button", { name: "恢复默认" }));
    expect(chipBtn).not.toHaveClass("is-modified");

    await user.type(textarea, "恢复默认模型继续");
    await user.click(screen.getByRole("button", { name: "发送" }));

    const secondBody = command.mock.calls[1]?.[1];
    expect(secondBody).not.toHaveProperty("model_override");
  });

  it("运行态默认排队模式，切换引导后显示「立即打断输出」勾选框，切回排队自动取消勾选并支持停止会话", async () => {
    const user = userEvent.setup();
    const command = vi.fn(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-02",
        idempotency_key: "idem-02",
        status: 202,
        result: { state: "stopped" },
      },
    }));
    const onAfterWrite = vi.fn();
    const hub = createMockHub({ command });

    render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="running"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        onAfterWrite={onAfterWrite}
      />,
    );

    const queueTab = screen.getByRole("tab", { name: "排队" });
    const steerTab = screen.getByRole("tab", { name: "引导" });
    expect(queueTab).toHaveAttribute("aria-selected", "true");
    expect(steerTab).toHaveAttribute("aria-selected", "false");
    expect(screen.queryByLabelText("立即打断输出")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "加入队列" })).toBeInTheDocument();

    // 切换到引导模式 -> 出现勾选框
    await user.click(steerTab);
    expect(steerTab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("button", { name: "发送引导" })).toBeInTheDocument();

    const interruptCheckbox = screen.getByRole("checkbox", { name: "立即打断输出" });
    expect(interruptCheckbox).not.toBeChecked();
    await user.click(interruptCheckbox);
    expect(interruptCheckbox).toBeChecked();

    // 切回排队 -> 隐藏勾选框并自动取消勾选
    await user.click(queueTab);
    expect(screen.queryByRole("checkbox", { name: "立即打断输出" })).not.toBeInTheDocument();
    await user.click(steerTab);
    expect(screen.getByRole("checkbox", { name: "立即打断输出" })).not.toBeChecked();

    // 勾选「立即打断输出」并发送引导消息
    await user.click(screen.getByRole("checkbox", { name: "立即打断输出" }));
    await user.type(screen.getByLabelText("输入发给 Agent 的消息"), "先别改迁移脚本，先修单测");
    await user.click(screen.getByRole("button", { name: "发送引导" }));

    expect(command).toHaveBeenCalledWith(
      "/api/tasks/task-01/agent-sessions/sess-01/messages",
      {
        ...EXPECTED_VERSION_BODY,
        content: "先别改迁移脚本，先修单测",
        mode: "steer",
        interrupt_streaming: true,
      },
      "POST",
      { lockKey: "session:sess-01:send", suppressErrorToast: true },
    );
    // 发送后勾选框复位
    expect(screen.getByRole("checkbox", { name: "立即打断输出" })).not.toBeChecked();

    // 点击停止按钮调用 POST .../stop 并携带版本三元组
    await user.click(screen.getByRole("button", { name: "停止" }));
    expect(command).toHaveBeenLastCalledWith(
      "/api/tasks/task-01/agent-sessions/sess-01/stop",
      {
        ...EXPECTED_VERSION_BODY,
        reason: "用户手动请求停止当前会话",
      },
      "POST",
      { lockKey: "session:sess-01:stop", suppressErrorToast: true },
    );
  });

  it("待发队列条支持行内编辑保存(PATCH)、排队一键转引导(PATCH mode=steer) 与撤回(DELETE 携带版本三元组 Body)", async () => {
    const user = userEvent.setup();
    const command = vi.fn<Hub["command"]>(async () => ({ ok: true }));
    const onAfterWrite = vi.fn();
    const hub = createMockHub({ command });

    const pendingInputs: AgentSessionInputView[] = [
      createPendingInput({
        input_id: "inp-q-1",
        mode: "queue",
        content: "补充环境变量文档",
        model_override: {
          model_config_id: "cfg-claude",
          model_name: "claude-sonnet-4-5",
          reasoning_effort: null,
          service_tier: null,
          max_output_tokens: null,
        },
      }),
      createPendingInput({
        input_id: "inp-s-2",
        mode: "steer",
        interrupt_streaming: true,
        content: "优先排查数据库死锁",
      }),
    ];

    render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="running"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={pendingInputs}
        onAfterWrite={onAfterWrite}
      />,
    );

    const queueRegion = screen.getByRole("region", { name: "待发送消息队列" });
    expect(within(queueRegion).getByText("待发消息（2）")).toBeInTheDocument();
    expect(within(queueRegion).getByText("排队")).toBeInTheDocument();
    expect(within(queueRegion).getByText("引导·打断")).toBeInTheDocument();
    expect(within(queueRegion).getByText("claude-sonnet-4-5")).toBeInTheDocument();

    // 只有 queue 条目展示「转引导」按钮
    const promoteBtns = within(queueRegion).getAllByRole("button", { name: "转引导" });
    expect(promoteBtns).toHaveLength(1);

    // 1. 行内编辑保存 -> PATCH .../messages/{input_id}
    const editButtons = within(queueRegion).getAllByTitle("编辑该条消息");
    await user.click(editButtons[0]);
    const editInput = within(queueRegion).getByDisplayValue("补充环境变量文档");
    await user.clear(editInput);
    await user.type(editInput, "补充环境变量与重试说明");
    await user.click(within(queueRegion).getByRole("button", { name: "保存" }));

    expect(command).toHaveBeenNthCalledWith(
      1,
      "/api/tasks/task-01/agent-sessions/sess-01/messages/inp-q-1",
      {
        ...EXPECTED_VERSION_BODY,
        content: "补充环境变量与重试说明",
      },
      "PATCH",
      { lockKey: "session:sess-01:patch:inp-q-1", suppressErrorToast: true },
    );

    // 2. 排队一键转引导 -> PATCH .../messages/{input_id} { mode: "steer" }
    await user.click(within(queueRegion).getByRole("button", { name: "转引导" }));
    expect(command).toHaveBeenNthCalledWith(
      2,
      "/api/tasks/task-01/agent-sessions/sess-01/messages/inp-q-1",
      {
        ...EXPECTED_VERSION_BODY,
        mode: "steer",
      },
      "PATCH",
      { lockKey: "session:sess-01:steer:inp-q-1", suppressErrorToast: true },
    );

    // 3. 撤回待发消息 -> DELETE .../messages/{input_id} 且显式携带版本三元组 JSON Body
    const withdrawButtons = within(queueRegion).getAllByRole("button", { name: "撤回该条消息" });
    await user.click(withdrawButtons[1]);
    expect(command).toHaveBeenNthCalledWith(
      3,
      "/api/tasks/task-01/agent-sessions/sess-01/messages/inp-s-2",
      { ...EXPECTED_VERSION_BODY },
      "DELETE",
      { lockKey: "session:sess-01:delete:inp-s-2", suppressErrorToast: true },
    );
    expect(onAfterWrite).toHaveBeenCalledTimes(3);
  });

  it("双口径上下文与累计用量按 <75% / 75–90% / ≥90% 阈值展示样式，悬停与聚焦时分两段展示最近一次请求与本会话累计消耗", () => {
    // 边界阈值单测校验
    expect(formatContextAndTps({ context_tokens: 148000, context_window_tokens: 200000 }).tone).toBe("normal");
    expect(formatContextAndTps({ context_tokens: 150000, context_window_tokens: 200000 }).tone).toBe("warn");
    expect(formatContextAndTps({ context_tokens: 178000, context_window_tokens: 200000 }).tone).toBe("warn");
    expect(formatContextAndTps({ context_tokens: 180000, context_window_tokens: 200000 }).tone).toBe("danger");

    const hub = createMockHub();
    const normalMetrics: AgentSessionMetrics = {
      live: false,
      context_tokens: 60000,
      context_window_tokens: 200000,
      input_tokens: 50000,
      cached_input_tokens: 25000,
      cache_write_tokens: 3000,
      output_tokens: 1200,
      ttft_ms: 420,
      generation_ms: 3500,
      output_tps: 42.3,
      session_usage: {
        request_count: 5,
        known_usage_request_count: 4,
        unknown_usage_request_count: 1,
        input_tokens: 170000,
        cached_input_tokens: 85000,
        cache_write_tokens: 6000,
        output_tokens: 12400,
        total_tokens: 182400,
      },
    };

    const { rerender } = render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="idle"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        metrics={normalMetrics}
      />,
    );

    // 常规态 (<75%)：底部简略触发器只展示上下文占比与速度，不塞累计文字撑换行
    const trigger = screen.getByRole("button", { name: /60k \/ 200k \(30%\) · 42\.3 tok\/s/ });
    expect(trigger).not.toHaveTextContent("累计");
    expect(trigger).not.toHaveClass("warn");
    expect(trigger).not.toHaveClass("danger");

    // 聚焦展开双段明细浮层，不再显示旧的误导标题
    fireEvent.focus(trigger);
    const tooltip = screen.getByRole("tooltip");
    expect(within(tooltip).queryByText("本轮上下文与生成指标")).not.toBeInTheDocument();
    expect(within(tooltip).getByText("当前上下文窗口（最近一次请求）")).toBeInTheDocument();
    expect(within(tooltip).getByText("本会话累计消耗")).toBeInTheDocument();
    expect(within(tooltip).getByRole("progressbar", { name: "上下文占用比例" })).toHaveAttribute(
      "aria-valuenow",
      "30",
    );
    expect(within(tooltip).getByText("50k")).toBeInTheDocument();
    expect(within(tooltip).getByText("含缓存写入 3k")).toBeInTheDocument();
    expect(within(tooltip).getByText("25k · 50%")).toBeInTheDocument();
    expect(within(tooltip).getByText("1.2k")).toBeInTheDocument();
    expect(within(tooltip).getByText("42.3 tok/s · 420ms")).toBeInTheDocument();
    expect(within(tooltip).getByText("耗时 3.5s")).toBeInTheDocument();
    expect(within(tooltip).getByText("182k · 5 次请求")).toBeInTheDocument();
    expect(within(tooltip).getByText(/含 1 次请求缺少用量数据待核对/)).toBeInTheDocument();
    expect(within(tooltip).getByText("170k")).toBeInTheDocument();
    expect(within(tooltip).getByText("85k · 50%")).toBeInTheDocument();
    expect(within(tooltip).getByText("12.4k")).toBeInTheDocument();
    expect(within(tooltip).getByText("6k")).toBeInTheDocument();

    fireEvent.blur(trigger);
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();

    // 警告态 (75%–90%) + 流式实时速率提示
    const warnMetrics: AgentSessionMetrics = {
      ...normalMetrics,
      live: true,
      context_tokens: 164000,
      context_window_tokens: 200000,
    };
    rerender(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="running"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        metrics={warnMetrics}
      />,
    );
    const warnTrigger = screen.getByRole("button", { name: /164k \/ 200k \(82%\)/ });
    expect(warnTrigger).toHaveClass("warn");
    fireEvent.mouseEnter(warnTrigger.parentElement as HTMLElement);
    const liveTooltip = screen.getByRole("tooltip");
    expect(within(liveTooltip).getByText("实时速度 · TTFT")).toBeInTheDocument();
    expect(within(liveTooltip).getByText(/速率为实时值，输入\/输出 Token 保留上次已完成请求的精确统计/)).toBeInTheDocument();
    fireEvent.mouseLeave(warnTrigger.parentElement as HTMLElement);
    expect(screen.queryByRole("tooltip")).not.toBeInTheDocument();

    // 危险态 (≥90%)
    const dangerMetrics: AgentSessionMetrics = {
      ...normalMetrics,
      live: false,
      context_tokens: 184000,
      context_window_tokens: 200000,
    };
    rerender(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="idle"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        metrics={dangerMetrics}
      />,
    );
    const dangerTrigger = screen.getByRole("button", { name: /184k \/ 200k \(92%\)/ });
    expect(dangerTrigger).toHaveClass("danger");
  });

  it("支持 Enter 发送、Shift+Enter 换行、Alt+S 切模式、Ctrl+. 停止、空框 ArrowUp 载入编辑，且 isComposing 不误发", async () => {
    const user = userEvent.setup();
    const command = vi.fn(async () => ({
      ok: true,
      receipt: {
        command_id: "cmd-kbd",
        idempotency_key: "idem-kbd",
        status: 202,
        result: { state: "stopped" },
      },
    }));
    const hub = createMockHub({ command });
    const pendingInputs = [
      createPendingInput({ input_id: "inp-1", content: "第一条排队消息" }),
      createPendingInput({ input_id: "inp-2", content: "最后一条排队消息" }),
    ];

    render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="running"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={pendingInputs}
      />,
    );

    const textarea = screen.getByLabelText("输入发给 Agent 的消息");

    // 1. 空框按 ArrowUp 载入最后一条排队消息进入行内编辑
    fireEvent.keyDown(textarea, { key: "ArrowUp" });
    expect(screen.getByDisplayValue("最后一条排队消息")).toBeInTheDocument();
    fireEvent.keyDown(screen.getByDisplayValue("最后一条排队消息"), { key: "Escape" });
    expect(screen.queryByDisplayValue("最后一条排队消息")).not.toBeInTheDocument();

    // 2. Alt+S 切换排队 / 引导模式
    expect(screen.getByRole("tab", { name: "排队" })).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(textarea, { key: "s", altKey: true });
    expect(screen.getByRole("tab", { name: "引导" })).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(textarea, { key: "s", altKey: true });
    expect(screen.getByRole("tab", { name: "排队" })).toHaveAttribute("aria-selected", "true");

    // 3. 输入法组合态 (isComposing: true) 按 Enter 不误发
    await user.type(textarea, "中文输入中");
    const composingEvt = new KeyboardEvent("keydown", {
      key: "Enter",
      bubbles: true,
      cancelable: true,
      isComposing: true,
    });
    fireEvent(textarea, composingEvt);
    expect(command).not.toHaveBeenCalled();

    // 4. Shift+Enter 换行不触发发送
    await user.keyboard("{Shift>}{Enter}{/Shift}第二行");
    expect(command).not.toHaveBeenCalled();
    expect((textarea as HTMLTextAreaElement).value).toBe("中文输入中\n第二行");

    // 5. Enter 发送消息
    await user.keyboard("{Enter}");
    await waitFor(() => {
      expect(command).toHaveBeenCalledTimes(1);
    });
    expect(command).toHaveBeenCalledWith(
      "/api/tasks/task-01/agent-sessions/sess-01/messages",
      expect.objectContaining({
        ...EXPECTED_VERSION_BODY,
        content: "中文输入中\n第二行",
        mode: "queue",
      }),
      "POST",
      expect.any(Object),
    );

    // 6. Ctrl+. 触发停止当前会话
    fireEvent.keyDown(textarea, { key: ".", ctrlKey: true });
    await waitFor(() => {
      expect(command).toHaveBeenCalledTimes(2);
    });
    expect(command).toHaveBeenLastCalledWith(
      "/api/tasks/task-01/agent-sessions/sess-01/stop",
      {
        ...EXPECTED_VERSION_BODY,
        reason: "用户手动请求停止当前会话",
      },
      "POST",
      expect.any(Object),
    );
  });

  it("终态或只读态禁止发送、隐藏队列操作区并显示「新建后续任务」入口", async () => {
    const user = userEvent.setup();
    const onNewTask = vi.fn();
    const hub = createMockHub();

    const { rerender } = render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="completed"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[createPendingInput()]}
        onNewTask={onNewTask}
      />,
    );

    expect(screen.queryByLabelText("输入发给 Agent 的消息")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "待发送消息队列" })).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("该任务已收尾，不可继续发送消息。");

    const newTaskBtn = screen.getByRole("button", { name: "新建后续任务" });
    await user.click(newTaskBtn);
    expect(onNewTask).toHaveBeenCalledTimes(1);

    // 只读态自定义原因校验
    rerender(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="idle"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        readOnly
        readOnlyReason="当前账号仅拥有只读查看权限。"
        onNewTask={onNewTask}
      />,
    );
    expect(screen.queryByLabelText("输入发给 Agent 的消息")).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("当前账号仅拥有只读查看权限。");
    expect(screen.getByRole("button", { name: "新建后续任务" })).toBeInTheDocument();
  });

  it("运行中遇到后台进度导致的版本冲突时自动刷新版本号重试；控制版本变化时拒绝静默重试", async () => {
    const user = userEvent.setup();
    const command = vi
      .fn<Hub["command"]>()
      .mockResolvedValueOnce({ ok: false, error: "resource_revision_conflict" })
      .mockResolvedValueOnce({ ok: true });
    const query = vi.fn().mockResolvedValueOnce({
      task_id: "task-01",
      version: 9,
      control_revision: VERSION_TRIPLE.control_revision,
      input_validity_revision: VERSION_TRIPLE.input_validity_revision,
    });
    const onAfterWrite = vi.fn();
    const hub = createMockHub({ command, query: query as unknown as Hub["query"] });

    const { unmount } = render(
      <AgentComposer
        hub={hub}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="running"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
        onAfterWrite={onAfterWrite}
      />,
    );

    const textarea = screen.getByLabelText("输入发给 Agent 的消息");
    await user.type(textarea, "请顺便检查日志格式");
    await user.click(screen.getByRole("button", { name: "加入队列" }));

    await waitFor(() => {
      expect(command).toHaveBeenCalledTimes(2);
    });
    expect(query).toHaveBeenCalledWith("/api/tasks/task-01");
    expect(command).toHaveBeenLastCalledWith(
      "/api/tasks/task-01/agent-sessions/sess-01/messages",
      {
        expected_version: 9,
        expected_control_revision: VERSION_TRIPLE.control_revision,
        expected_input_validity_revision: VERSION_TRIPLE.input_validity_revision,
        content: "请顺便检查日志格式",
        mode: "queue",
        interrupt_streaming: false,
      },
      "POST",
      expect.any(Object),
    );
    expect(onAfterWrite).toHaveBeenCalledTimes(1);
    unmount();

    // 当 control_revision 变更（如任务被取消或暂停）时，不静默重试
    const command2 = vi.fn<Hub["command"]>().mockResolvedValueOnce({ ok: false, error: "resource_revision_conflict" });
    const query2 = vi.fn().mockResolvedValueOnce({
      task_id: "task-01",
      version: 10,
      control_revision: VERSION_TRIPLE.control_revision + 1,
      input_validity_revision: VERSION_TRIPLE.input_validity_revision,
    });
    const hub2 = createMockHub({ command: command2, query: query2 as unknown as Hub["query"] });
    render(
      <AgentComposer
        hub={hub2}
        taskId="task-01"
        sessionId="sess-01"
        sessionState="running"
        versionTriple={VERSION_TRIPLE}
        pendingInputs={[]}
      />,
    );
    await user.type(screen.getByLabelText("输入发给 Agent 的消息"), "已被取消的任务消息");
    await user.click(screen.getByRole("button", { name: "加入队列" }));
    await waitFor(() => {
      expect(screen.getByText(/操作未完成/)).toBeInTheDocument();
    });
    expect(command2).toHaveBeenCalledTimes(1);
  });
});
