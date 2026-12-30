import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import {
  applyStreamFrame,
  applyStreamStatus,
  applyTimelineItems,
  buildInitialThreadState,
  mergeMetrics,
  parseRetrySummary,
  syncSessionSummary,
  type AssistantTextFeedItem,
  type SubagentEventFeedItem,
  type ThinkingFeedItem,
  type ToolCallFeedItem,
} from "../components/agent-conversation";
import { IncidentHeaderAndStatus } from "../components/incident-detail/IncidentHeaderAndStatus";
import {
  areIncidentsCorrelated,
  buildIncidentCorrelationMap,
  CORRELATION_WINDOW_MS,
  getRelatedIncidents,
} from "../components/incident-detail/relatedIncidents";
import {
  findRestartLiveStatus,
  resolveRestartStatus,
  RESTART_STATUS_LABELS,
} from "../components/incident-detail/restartStatus";
import { IncidentRestarts } from "../components/IncidentRestarts";
import { pruneDeletedTasksFromInbox, shouldRefreshInboxAfterOverview } from "../hub/useHubSync";
import type { AppNavigation } from "../lib/navigation";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import type {
  AgentSessionInputView,
  AgentSessionStreamFrame,
  AgentSessionStreamStatus,
  AgentSessionTimelinePage,
  IncidentDetailView,
  IncidentResponseItemView,
  IncidentView,
  ProjectInbox,
  RestartListView,
  RestartOperationView,
  TaskAgentSessionSummary,
} from "../types";
import type { Hub } from "../useHub";

function createStreamFrame(
  partial: Partial<AgentSessionStreamFrame> & Pick<AgentSessionStreamFrame, "seq" | "kind">,
): AgentSessionStreamFrame {
  return {
    schema_revision: "agent-session-stream-r1",
    session_id: "sess-agent-01",
    run_id: "run-001",
    created_at: "2026-12-28T02:00:00Z",
    ...partial,
  };
}

function createPendingInput(overrides: Partial<AgentSessionInputView> = {}): AgentSessionInputView {
  return {
    input_id: "inp-01",
    session_id: "sess-agent-01",
    sender_kind: "human",
    sender_id: "user-linqing",
    mode: "queue",
    interrupt_streaming: false,
    content: "补充异常分支单测",
    model_override: null,
    state: "pending",
    consumed_by_run_id: null,
    created_at: "2026-12-28T02:00:00Z",
    updated_at: "2026-12-28T02:00:00Z",
    consumed_at: null,
    ...overrides,
  };
}

function createSessionSummary(
  overrides: Partial<TaskAgentSessionSummary> = {},
): TaskAgentSessionSummary {
  return {
    session_id: "sess-agent-01",
    version: 3,
    state: "running",
    parent_session_id: null,
    session_kind: "primary",
    title: "主开发会话",
    work_item_id: "wi-01",
    policy: {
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
    },
    last_activity_at: "2026-12-28T02:00:00Z",
    last_context_tokens: 40000,
    last_context_window_tokens: 200000,
    last_output_tps: 35.5,
    last_metrics: null,
    cumulative_usage: null,
    runs: [
      {
        run_id: "run-001",
        state: "running",
        request_count: 1,
        reserved_cost: "0.02",
        created_at: "2026-12-28T02:00:00Z",
        started_at: "2026-12-28T02:00:01Z",
        deadline_at: null,
        tool_protocol_revision: "named-r7",
        reason_code: null,
        handoff_summary: null,
        work_item_id: "wi-01",
        work_item_revision: 1,
      },
    ],
    ...overrides,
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

function createMockHub(overrides: Partial<Hub> = {}): Hub {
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
    availableActions: ["resource.read", "maintenance.request", "maintenance.approve", "incident.respond"],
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
    writable: true,
    connectedLive: true,
    can: vi.fn(() => true),
    whyCannot: vi.fn(() => undefined),
    ...overrides,
  };
}

function createSampleIncident(overrides: Partial<IncidentView> = {}): IncidentView {
  return {
    incident_id: "inc-default",
    project_id: "proj-demo",
    binding_id: "bind-prod",
    environment_id: "prod",
    delivery_id: "deliv-01",
    group_key: "grp-01",
    source: "container",
    reason: "container_exited",
    severity: "critical",
    impact: "api 服务容器异常退出",
    policy_id: null,
    command_id: null,
    affected_services: ["api"],
    status: "investigating",
    opened_at: "2026-12-28T01:00:00Z",
    updated_at: "2026-12-28T01:02:00Z",
    first_failed_at: "2026-12-28T01:00:00Z",
    last_observed_at: "2026-12-28T01:02:00Z",
    trigger_sample: null,
    live_source: null,
    owner_id: "user-linqing",
    owner_display_name: "林清",
    acknowledged_at: null,
    acknowledged_by: null,
    acknowledged_by_display_name: null,
    has_business_probes: true,
    required_probe_keys: ["api-health"],
    previous_id: null,
    revision: 1,
    resolved_at: null,
    closed_at: null,
    drift_id: null,
    confirmed_plan_id: "plan-prod-01",
    confirmed_operation_id: "op-dep-01",
    confirmed_release_id: "rel-01",
    confirmed_services: ["api"],
    ...overrides,
  };
}

function createRestartOp(overrides: Partial<RestartOperationView> = {}): RestartOperationView {
  return {
    operation_id: "op-restart-01",
    plan_digest: "sha256:restartplan01",
    plan: {
      binding: {
        binding_id: "bind-prod",
        project_id: "proj-demo",
        environment_id: "prod",
        target_id: "target-main",
        installation_id: "inst-main",
        namespace: "prod-ns",
      },
      deployment_id: "op-dep-01",
      environment_revision: 2,
      release_id: "rel-01",
      config_revision_id: "cfg-rev-01",
      database_revision: null,
      services: ["api"],
      service_sources: {},
      loaded_image_ids: { api: "sha256:img-api-01" },
      service_states: { api: "running" },
      observation_id: "obs-01",
      state_digest: "sha256:state-01",
      executor_instance: "remote-agent-01",
      generation: 1,
      policy_revision: 1,
      authorization_revision: 1,
      expires_at: "2026-12-28T03:00:00Z",
      impact: "重启 api 常驻服务，期间短时中断约 5 秒",
    },
    grant_id: "grant-01",
    incident_id: "inc-container-01",
    command_id: "cmd-restart-01",
    requested_by: "林清",
    created_at: "2026-12-28T01:05:00Z",
    approval_command_id: "cmd-approve-01",
    approved_by: "林清",
    approved_at: "2026-12-28T01:05:30Z",
    preauthorization_revision: null,
    status: "issued",
    result: null,
    revision: 2,
    reason: "重启异常退出进程",
    ...overrides,
  };
}

describe("Agent 实时流归并、重启终态一致性与关联故障识别", () => {
  describe("agent-session-stream-r1 会话流状态机、时间线衔接与指标归并", () => {
    it("applyStreamFrame 实现 seq 去重、跨 Run 单调游标、工具调用合并、待发队列同步与流式草稿归档衔接", () => {
      let state = buildInitialThreadState(createSessionSummary());
      expect(state.sessionId).toBe("sess-agent-01");
      expect(state.metrics.context_tokens).toBe(40000);
      expect(state.metrics.context_usage_ratio).toBeCloseTo(0.2);

      // 忽略其他 session_id 的帧
      const ignoredWrongSession = applyStreamFrame(
        state,
        createStreamFrame({ session_id: "sess-other", seq: 1, kind: "text_delta", text: "忽略" }),
      );
      expect(ignoredWrongSession).toBe(state);

      // seq 1: 请求启动
      state = applyStreamFrame(
        state,
        createStreamFrame({
          seq: 1,
          kind: "request_started",
          request_sequence: 1,
          request_record_id: "req-01",
          model_name: "gpt-5.4",
          api_protocol: "openai_responses",
          reasoning_effort: "high",
          service_tier: "priority",
        }),
      );
      expect(state.currentRequest).toMatchObject({
        requestSequence: 1,
        requestRecordId: "req-01",
        modelName: "gpt-5.4",
        reasoningEffort: "high",
        serviceTier: "priority",
      });

      // seq 2-3: 思考分片连续拼接；重复 seq 3 被去重丢弃
      state = applyStreamFrame(state, createStreamFrame({ seq: 2, kind: "thinking_delta", text: "先检查配置，" }));
      state = applyStreamFrame(state, createStreamFrame({ seq: 3, kind: "thinking_delta", text: "再补单测。" }));
      const dupSeqState = applyStreamFrame(
        state,
        createStreamFrame({ seq: 3, kind: "thinking_delta", text: "重复分片" }),
      );
      expect(dupSeqState).toBe(state);

      // seq 4: 工具调用 + seq 5: 工具返回归并为同一条 ToolCallFeedItem，且自动固化前序思考草稿
      state = applyStreamFrame(
        state,
        createStreamFrame({
          seq: 4,
          kind: "tool_call",
          tool_call_id: "call-read-01",
          tool_name: "workspace_read_file",
          action: "workspace.read_file",
          display_kind: "code",
          tool_status: "executing",
          arguments_summary: "path=compose.yaml",
          summary: "读取工作区文件",
        }),
      );
      state = applyStreamFrame(
        state,
        createStreamFrame({
          seq: 5,
          kind: "tool_result",
          tool_call_id: "call-read-01",
          tool_status: "returned",
          operation_id: "op-read-01",
          output_summary: "已读取 128 行配置",
          has_full_io: true,
          duration_ms: 85,
          ok: true,
        }),
      );

      // seq 6: 流式正文分片
      state = applyStreamFrame(state, createStreamFrame({ seq: 6, kind: "text_delta", text: "配置核对完毕。" }));

      const thinkingItems = state.items.filter((item): item is ThinkingFeedItem => item.kind === "thinking");
      expect(thinkingItems).toHaveLength(1);
      expect(thinkingItems[0]).toMatchObject({
        text: "先检查配置，再补单测。",
        streaming: false,
        source: "stream",
      });

      const toolItems = state.items.filter((item): item is ToolCallFeedItem => item.kind === "tool_call");
      expect(toolItems).toHaveLength(1);
      expect(toolItems[0]).toMatchObject({
        toolCallId: "call-read-01",
        displayKind: "code",
        toolStatus: "returned",
        argumentsSummary: "path=compose.yaml",
        outputSummary: "已读取 128 行配置",
        operationId: "op-read-01",
        hasFullIo: true,
        durationMs: 85,
        ok: true,
      });

      // 归档时间线回放：流式草稿平滑替换为持久化 timeline 项且不重复
      const timelinePage: AgentSessionTimelinePage = {
        session_id: "sess-agent-01",
        task_id: "task-demo-01",
        next_cursor: 3,
        has_more: false,
        prev_cursor: null,
        has_older: false,
        latest_turn_seq: 3,
        stream_cursor: 6,
        pending_inputs: [createPendingInput({ input_id: "inp-q-1", mode: "queue", content: "顺便检查端口" })],
        items: [
          {
            session_id: "sess-agent-01",
            turn_seq: 1,
            run_id: "run-001",
            kind: "thinking",
            input_id: null,
            tool_call_id: null,
            child_session_id: null,
            payload: { text: "先检查配置，再补单测。" },
            created_at: "2026-12-28T02:00:02Z",
          },
          {
            session_id: "sess-agent-01",
            turn_seq: 2,
            run_id: "run-001",
            kind: "tool_call",
            input_id: null,
            tool_call_id: "call-read-01",
            child_session_id: null,
            payload: {
              tool_name: "workspace_read_file",
              action: "workspace.read_file",
              display_kind: "code",
              tool_status: "returned",
              operation_id: "op-read-01",
              output_summary: "已读取 128 行配置",
              has_full_io: true,
              duration_ms: 85,
              ok: true,
            },
            created_at: "2026-12-28T02:00:04Z",
          },
          {
            session_id: "sess-agent-01",
            turn_seq: 3,
            run_id: "run-001",
            kind: "assistant_text",
            input_id: null,
            tool_call_id: null,
            child_session_id: null,
            payload: { text: "配置核对完毕。" },
            created_at: "2026-12-28T02:00:06Z",
          },
        ],
      };

      state = applyTimelineItems(state, timelinePage);
      expect(state.lastTurnSeq).toBe(3);
      expect(state.timelineRunIds).toContain("run-001");
      expect(state.pendingInputs).toHaveLength(1);
      expect(state.items).toHaveLength(3);
      expect(state.items.every(item => item.source === "timeline")).toBe(true);
      const archivedAssistant = state.items.find(
        (item): item is AssistantTextFeedItem => item.kind === "assistant_text",
      );
      expect(archivedAssistant?.streaming).toBe(false);

      // 同步 run-001 进入终态后，迟到的 run-001 历史文本增量被忽略，避免历史回放污染
      state = syncSessionSummary(
        state,
        createSessionSummary({
          runs: [
            {
              ...createSessionSummary().runs[0],
              run_id: "run-001",
              state: "succeeded",
            },
          ],
        }),
      );
      const afterStaleHistorical = applyStreamFrame(
        state,
        createStreamFrame({ seq: 7, run_id: "run-001", kind: "text_delta", text: "迟到的历史分片" }),
      );
      expect(afterStaleHistorical.items).toHaveLength(3);
      expect(afterStaleHistorical.cursor).toBe(7);

      // 跨 Run 单调游标：run-002 消费排队消息并继续递增 seq
      state = applyStreamFrame(
        afterStaleHistorical,
        createStreamFrame({
          seq: 8,
          run_id: "run-002",
          kind: "user_message",
          input_id: "inp-q-1",
          input_mode: "steer",
          text: "顺便检查端口",
        }),
      );
      expect(state.activeRunId).toBe("run-002");
      expect(state.cursor).toBe(8);
      expect(state.pendingInputs).toHaveLength(0);
      expect(state.items.some(item => item.kind === "steer_message" && item.inputId === "inp-q-1")).toBe(true);

      // subagent 增量帧合并与持久化时间线补全（状态、合并文件、冲突）
      state = applyStreamFrame(
        state,
        createStreamFrame({
          seq: 9,
          run_id: "run-002",
          kind: "subagent",
          child_session_id: "child-01",
          child_title: "排查端口冲突",
          child_state: "running",
          summary: "正在扫描 compose 端口映射",
        }),
      );
      state = applyTimelineItems(state, {
        session_id: "sess-agent-01",
        task_id: "task-demo-01",
        next_cursor: 4,
        has_more: false,
        prev_cursor: null,
        has_older: false,
        latest_turn_seq: 4,
        stream_cursor: 9,
        pending_inputs: [],
        items: [
          {
            session_id: "sess-agent-01",
            turn_seq: 4,
            run_id: "run-002",
            kind: "subagent_event",
            input_id: null,
            tool_call_id: "call-sub-01",
            child_session_id: "child-01",
            payload: {
              event: "integrated",
              access_mode: "write_isolated",
              state: "completed",
              branch: "feat/port-fix",
              changed_files: ["compose.yaml"],
              integrated_commit: "1234567890abcdef",
              conflicts: [{ path: "compose.yaml" }],
            },
            created_at: "2026-12-28T02:01:00Z",
          },
        ],
      });
      const subItem = state.items.find(
        (item): item is SubagentEventFeedItem => item.kind === "subagent_event",
      );
      expect(subItem).toMatchObject({
        childSessionId: "child-01",
        title: "排查端口冲突",
        state: "completed",
        accessMode: "write_isolated",
        branch: "feat/port-fix",
        changedFiles: ["compose.yaml"],
        integratedCommit: "1234567890abcdef",
        conflicts: [{ path: "compose.yaml" }],
      });
    });

    it("正确处理重试摘要、status 提示、truncated 截断、applyStreamStatus 终态收敛与 mergeMetrics 精确用量保护", () => {
      // parseRetrySummary 覆盖常见错误码与非重试文本
      expect(parseRetrySummary("model_request_retry:http_429:2/5:3000")).toEqual({
        reason: "http_429",
        reasonLabel: "模型接口限流 (429)",
        attempt: 2,
        maxAttempts: 5,
        delayMs: 3000,
      });
      expect(parseRetrySummary("model_request_retry:http_503:1/4:2000")?.reasonLabel).toBe(
        "模型服务暂时繁忙 (503)",
      );
      expect(parseRetrySummary("model_request_retry:http_522:1/3:1500")?.reasonLabel).toBe(
        "模型网关暂时异常 (522)",
      );
      expect(parseRetrySummary("model_request_retry:read_timeout:1/3:1500")?.reasonLabel).toBe(
        "等待模型响应超时",
      );
      expect(parseRetrySummary("model_request_retry:stream_incomplete:2/3:1000")?.reasonLabel).toBe(
        "输出流中途断开",
      );
      expect(parseRetrySummary("普通请求说明")).toBeNull();

      // mergeMetrics：live === true 流式实时速率保护已落盘的精确 context_tokens，非 live 持久化值可更新
      const exactMetrics = mergeMetrics(
        {},
        {
          live: false,
          context_tokens: 60000,
          context_window_tokens: 200000,
          input_tokens: 58000,
          output_tokens: 2000,
          output_tps: 40.2,
        },
      );
      expect(exactMetrics.context_usage_ratio).toBeCloseTo(0.3);

      const protectedMetrics = mergeMetrics(exactMetrics, {
        live: true,
        context_tokens: 45000,
        context_usage_ratio: 0.225,
        output_tps: 48.0,
      });
      expect(protectedMetrics.live).toBe(true);
      expect(protectedMetrics.context_tokens).toBe(60000);
      expect(protectedMetrics.context_usage_ratio).toBeCloseTo(0.3);
      expect(protectedMetrics.output_tps).toBe(48.0);

      // 非 live 持久化指标（含精确用量或仅汇总 context_tokens）均可正常刷新 context_tokens
      const updatedExact = mergeMetrics(protectedMetrics, {
        live: false,
        context_tokens: 80000,
        input_tokens: 76000,
        output_tokens: 4000,
      });
      expect(updatedExact.live).toBe(false);
      expect(updatedExact.context_tokens).toBe(80000);
      expect(updatedExact.context_usage_ratio).toBeCloseTo(0.4);

      // 重试帧、空 status 兜底、truncated 标记与 applyStreamStatus 退出活跃态收敛
      let state = buildInitialThreadState(null, "sess-agent-01");
      state = applyStreamFrame(state, createStreamFrame({ seq: 1, kind: "text_delta", text: "正在生成" }));
      state = applyStreamFrame(
        state,
        createStreamFrame({
          seq: 2,
          kind: "request_started",
          summary: "model_request_retry:http_503:1/4:2000",
        }),
      );
      expect(state.retryNotice).toMatchObject({
        reason: "http_503",
        reasonLabel: "模型服务暂时繁忙 (503)",
        attempt: 1,
        maxAttempts: 4,
        delayMs: 2000,
      });

      // 三者均空时的 status 兜底提示
      state = applyStreamFrame(state, createStreamFrame({ seq: 3, kind: "status" }));
      expect(state.statusHint).toBe("正在整理本轮结论");

      // truncated 标记与 input_queue 更新
      state = applyStreamFrame(
        state,
        createStreamFrame({
          seq: 4,
          kind: "input_queue",
          pending_inputs: [createPendingInput({ input_id: "inp-99" })],
        }),
      );
      state = applyStreamFrame(state, createStreamFrame({ seq: 5, kind: "truncated" }));
      expect(state.streamTruncated).toBe(true);
      expect(state.pendingInputs.map(item => item.input_id)).toEqual(["inp-99"]);

      // applyStreamStatus 切至 idle 后固化草稿并清除 retryNotice / statusHint
      const finalStatus: AgentSessionStreamStatus = {
        schema_revision: "agent-session-stream-r1",
        session_id: "sess-agent-01",
        run_id: "run-001",
        state: "idle",
        request_count: 3,
        cursor: 12,
        pending_input_count: 0,
        pending_inputs: [],
        metrics: {
          context_tokens: 50000,
          context_window_tokens: 200000,
          input_tokens: 48000,
          output_tokens: 2000,
          output_tps: 44.5,
        },
      };
      state = applyStreamStatus(state, finalStatus);
      expect(state.sessionState).toBe("idle");
      expect(state.requestCount).toBe(3);
      expect(state.cursor).toBe(12);
      expect(state.pendingInputs).toHaveLength(0);
      expect(state.retryNotice).toBeNull();
      expect(state.statusHint).toBeNull();
      expect((state.items[0] as AssistantTextFeedItem).streaming).toBe(false);
      expect(state.metrics.context_tokens).toBe(50000);
      expect(state.metrics.output_tps).toBe(44.5);
    });
  });

  describe("服务重启成功终态在顶栏与子标签中的一致解析", () => {
    it("无论来自操作本体、节点结果还是处置时间线，成功重启均解析为「已执行完成」", () => {
      expect(RESTART_STATUS_LABELS.succeeded).toBe("已执行完成");

      // 场景 1：列表项 status 滞后为 issued，但节点 result 已报 succeeded
      expect(
        resolveRestartStatus({
          status: "issued",
          result: {
            operation_id: "op-restart-01",
            plan_digest: "sha256:plan",
            grant_id: "grant-01",
            executor_instance: "remote-01",
            generation: 1,
            status: "succeeded",
            observed_at: "2026-12-28T01:06:00Z",
            container_digest: null,
            before_digest: "sha256:before",
            after_digest: "sha256:after",
            loaded_image_ids: { api: "sha256:img-api-01" },
          },
        }),
      ).toBe("succeeded");

      // 场景 2：本体仍为 approved 且 result 为空，但统一处置时间线 live_status 已为 succeeded
      const responses: IncidentResponseItemView[] = [
        {
          response_id: "resp-01",
          incident_id: "inc-container-01",
          project_id: "proj-demo",
          binding_id: "bind-prod",
          kind: "restart",
          origin: "manual",
          target_kind: "restart_operation",
          target_id: "op-restart-01",
          observation_id: "obs-01",
          observed_at: "2026-12-28T01:06:00Z",
          environment_revision: 2,
          release_id: "rel-01",
          target_services: ["api"],
          delivery_id: "deliv-01",
          created_by: "user-linqing",
          created_by_display_name: "林清",
          command_id: "cmd-restart-01",
          created_at: "2026-12-28T01:05:00Z",
          live_status: "succeeded",
          live_detail: "服务已重新拉起",
          summary: "重启完成",
          finished_at: "2026-12-28T01:06:00Z",
        },
      ];
      const liveStatus = findRestartLiveStatus("op-restart-01", responses);
      expect(liveStatus).toBe("succeeded");
      expect(resolveRestartStatus({ status: "approved", result: null }, liveStatus)).toBe(
        "succeeded",
      );
    });

    it("渲染 IncidentRestarts 与 RestartOperationCard 时顶栏与子标签状态均展示「已执行完成」", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const incident = createSampleIncident({
        incident_id: "inc-container-01",
        status: "investigating",
      });

      const listOp = createRestartOp({ status: "issued", result: null, revision: 2 });
      const detailOp = createRestartOp({
        status: "issued",
        revision: 3,
        result: {
          operation_id: "op-restart-01",
          plan_digest: "sha256:restartplan01",
          grant_id: "grant-01",
          executor_instance: "remote-agent-01",
          generation: 1,
          status: "succeeded",
          observed_at: "2026-12-28T01:06:10Z",
          container_digest: null,
          before_digest: "sha256:before01",
          after_digest: "sha256:after01",
          loaded_image_ids: { api: "sha256:img-api-01" },
        },
      });
      const restartList: RestartListView = {
        items: [listOp],
        can_request: true,
        can_approve: true,
      };
      const responses: IncidentResponseItemView[] = [
        {
          response_id: "resp-01",
          incident_id: "inc-container-01",
          project_id: "proj-demo",
          binding_id: "bind-prod",
          kind: "restart",
          origin: "manual",
          target_kind: "restart_operation",
          target_id: "op-restart-01",
          observation_id: "obs-01",
          observed_at: "2026-12-28T01:06:10Z",
          environment_revision: 2,
          release_id: "rel-01",
          target_services: ["api"],
          delivery_id: "deliv-01",
          created_by: "user-linqing",
          created_by_display_name: "林清",
          command_id: "cmd-restart-01",
          created_at: "2026-12-28T01:05:00Z",
          live_status: "succeeded",
          live_detail: "节点已确认重启成功",
          summary: "服务重启完成",
          finished_at: "2026-12-28T01:06:10Z",
        },
      ];

      const hub = createMockHub({
        query: vi.fn(async (route: string) => {
          if (route.endsWith("/restarts/op-restart-01")) return detailOp;
          if (route.includes("/restarts?incident_id=")) return restartList;
          throw new Error(`未预期查询路由: ${route}`);
        }) as Hub["query"],
      });

      render(
        <IncidentRestarts
          hub={hub}
          nav={nav}
          incident={incident}
          environmentRevision={2}
          reload={0}
          services={["api"]}
          responses={responses}
        />,
      );

      // 顶栏与列表行均立即解析为「已执行完成」，不显示过时的「已发执行许可」
      const completedBadgesBefore = await screen.findAllByText("已执行完成");
      expect(completedBadgesBefore.length).toBeGreaterThanOrEqual(2);
      expect(screen.queryByText("已发执行许可，等待节点上报")).not.toBeInTheDocument();

      // 点击展开 RestartOperationCard 子卡片，核对子标签状态同样为「已执行完成」
      await user.click(screen.getByRole("button", { name: "核对原操作" }));
      const detailHeading = await screen.findByRole("heading", { name: /重启计划/ });
      const detailSection = detailHeading.closest("section");
      expect(detailSection).not.toBeNull();
      const completedInCard = within(detailSection as HTMLElement).getAllByText("已执行完成");
      expect(completedInCard.length).toBeGreaterThanOrEqual(1);
      expect(
        within(detailSection as HTMLElement).queryByText("已发执行许可，等待节点上报"),
      ).not.toBeInTheDocument();
    });
  });

  describe("同环境 5 分钟内 container 与 internal_http 关联故障自动识别", () => {
    it("自动识别同环境 5 分钟时间窗内的容器与机内 HTTP 关联故障，并正确处理超时窗和跨环境边界", () => {
      const containerInc = createSampleIncident({
        incident_id: "inc-container-01",
        binding_id: "bind-prod",
        source: "container",
        impact: "api 容器发生 OOM 退出",
        first_failed_at: "2026-12-28T01:00:00Z",
      });
      const probeIncWithin = createSampleIncident({
        incident_id: "inc-http-02",
        binding_id: "bind-prod",
        source: "internal_http",
        impact: "机内探针 /health 返回连接拒绝",
        first_failed_at: "2026-12-28T01:02:30Z",
      });
      const probeAtBoundary = createSampleIncident({
        incident_id: "inc-http-boundary",
        binding_id: "bind-prod",
        source: "internal_http",
        impact: "恰好 5 分钟边界的探针告警",
        first_failed_at: new Date(Date.parse("2026-12-28T01:00:00Z") + CORRELATION_WINDOW_MS).toISOString(),
      });
      const probeJustAfterWindow = createSampleIncident({
        incident_id: "inc-http-just-after",
        binding_id: "bind-prod",
        source: "internal_http",
        impact: "超过主故障 5 分钟边界 1 秒的探针告警",
        first_failed_at: "2026-12-28T01:05:01Z",
      });
      const probeFarOutsideWindow = createSampleIncident({
        incident_id: "inc-http-late",
        binding_id: "bind-prod",
        source: "internal_http",
        impact: "远超 5 分钟窗口的探针告警",
        first_failed_at: "2026-12-28T01:10:00Z",
      });
      const otherEnvInc = createSampleIncident({
        incident_id: "inc-other-env",
        binding_id: "bind-staging",
        environment_id: "staging",
        source: "internal_http",
        impact: "其他环境的探针告警",
        first_failed_at: "2026-12-28T01:00:20Z",
      });

      expect(areIncidentsCorrelated(containerInc, probeIncWithin)).toBe(true);
      expect(areIncidentsCorrelated(containerInc, probeAtBoundary)).toBe(true);
      expect(areIncidentsCorrelated(containerInc, probeJustAfterWindow)).toBe(false);
      expect(areIncidentsCorrelated(containerInc, probeFarOutsideWindow)).toBe(false);
      expect(areIncidentsCorrelated(containerInc, otherEnvInc)).toBe(false);

      const allItems = [probeIncWithin, containerInc, probeFarOutsideWindow, otherEnvInc];
      const map = buildIncidentCorrelationMap(allItems);

      const containerInfo = map.get("inc-container-01");
      expect(containerInfo?.clusterIds).toEqual(["inc-container-01", "inc-http-02"]);
      expect(containerInfo?.linkedProbeIncidents.map(item => item.incident_id)).toEqual([
        "inc-http-02",
      ]);
      expect(containerInfo?.linkedContainerIncident).toBeNull();

      const probeInfo = map.get("inc-http-02");
      expect(probeInfo?.clusterIds).toEqual(["inc-http-02", "inc-container-01"]);
      expect(probeInfo?.linkedContainerIncident?.incident_id).toBe("inc-container-01");

      // 非关联故障（超时窗或不同环境）不会混入该关联组
      expect(map.get("inc-http-late")?.relatedPeers).toHaveLength(0);
      expect(map.get("inc-other-env")?.relatedPeers).toHaveLength(0);
    });

    it("IncidentHeaderAndStatus 展示同环境容器与探针关联故障提示并支持一键切换查看", async () => {
      const user = userEvent.setup();
      const nav = createNav();
      const onSelectIncident = vi.fn();

      const containerInc = createSampleIncident({
        incident_id: "inc-container-01",
        source: "container",
        impact: "api 容器异常退出",
        first_failed_at: "2026-12-28T01:00:00Z",
      });
      const probeInc = createSampleIncident({
        incident_id: "inc-http-02",
        source: "internal_http",
        impact: "机内探针 /health 连续失败",
        first_failed_at: "2026-12-28T01:01:20Z",
      });

      const related = getRelatedIncidents(probeInc, [probeInc, containerInc]);
      const detail: IncidentDetailView = {
        incident: probeInc,
        delivery_id: "deliv-01",
        repair_delivery_ids: [],
        services: ["api"],
        probes: [],
        policy: null,
        samples: [],
        drift: null,
        recovery: ["等待探针恢复"],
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
        recovery_note: null,
        responses: [],
        remediation: null,
      };

      render(
        <IncidentHeaderAndStatus
          data={detail}
          nav={nav}
          tab="diagnosis"
          onTabChange={vi.fn()}
          probesOpen={false}
          onToggleProbes={vi.fn()}
          relatedIncidents={related}
          onSelectIncident={onSelectIncident}
          releaseId="rel-01"
          repairTaskIds={[]}
          investigationRunning={false}
          pendingNotificationsCount={0}
          isOpen
          canAnyRestart
          canQuickApproveRestart
          restarting={false}
          onOpenRestart={vi.fn()}
          canAnyRepair
          canQuickStartRepair
          startingRepair={false}
          onTriggerRepair={vi.fn()}
          canClaim={false}
          claiming={false}
          onClaim={vi.fn()}
          closing={false}
          onOpenClose={vi.fn()}
        />,
      );

      expect(screen.getByText("同一环境同期相关故障（1 条）")).toBeInTheDocument();
      expect(
        screen.getByText(/5 分钟内同一环境同时出现容器异常与探针告警/),
      ).toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: /容器主故障 · api 容器异常退出/ }));
      expect(onSelectIncident).toHaveBeenCalledWith("inc-container-01");
    });
  });

  describe("工作台实时同步与已删除任务清理", () => {
    it("静默刷新且显式要求刷新工作台（skipInbox: false）时不得跳过工作台拉取", () => {
      // 回归测试：SSE 批事件和命令回执都会以 { silent: true, skipInbox: false } 触发刷新
      expect(
        shouldRefreshInboxAfterOverview(
          { silent: true, skipInbox: false },
          { permissionChanged: false, streamChanged: false, hasInbox: true },
        ),
      ).toBe(true);
      expect(
        shouldRefreshInboxAfterOverview(
          { silent: true, skipInbox: true },
          { permissionChanged: true, streamChanged: true, hasInbox: false },
        ),
      ).toBe(false);
      expect(
        shouldRefreshInboxAfterOverview(
          { silent: true },
          { permissionChanged: false, streamChanged: false, hasInbox: true },
        ),
      ).toBe(false);
      expect(
        shouldRefreshInboxAfterOverview(
          { silent: true },
          { permissionChanged: false, streamChanged: false, hasInbox: false },
        ),
      ).toBe(true);
      expect(
        shouldRefreshInboxAfterOverview(
          { silent: true, manual: true },
          { permissionChanged: false, streamChanged: false, hasInbox: true },
        ),
      ).toBe(true);
      expect(
        shouldRefreshInboxAfterOverview(
          undefined,
          { permissionChanged: false, streamChanged: false, hasInbox: true },
        ),
      ).toBe(true);
    });

    it("任务删除后立即从工作台移除正在取消、进行中与人工测试项并修正待处理计数", () => {
      const baseInbox: ProjectInbox = {
        schema_revision: "inbox-r1",
        project_id: "proj-1",
        captured_at: "2026-12-29T07:22:00Z",
        action_required_count: 3,
        truncated: false,
        truncated_sections: {
          tasks: false,
          pending_approvals: false,
          config_needed: false,
          incident_actions: false,
          human_tests: false,
        },
        running_pipelines: [
          {
            task_id: "task-del-1",
            delivery_id: "del-1",
            title: "简单小游戏框架请求",
            state: "active",
            stage: "developing",
            step_index: 2,
            step_total: 5,
            progress_summary: "正在自动编写代码",
            work_item_total: 1,
            work_item_done: 0,
            workflow: {
              mode: "full",
              after_code: "merge",
              run_build: true,
              run_acceptance: true,
              release_mode: "inherit",
              deployment_binding_ids: null,
            },
            workflow_stages: ["start", "develop", "verify", "merge", "release"],
          },
          {
            task_id: "task-keep-2",
            delivery_id: "del-2",
            title: "继续完善小游戏框架开发",
            state: "active",
            stage: "developing",
            step_index: 2,
            step_total: 5,
            progress_summary: "正在自动编写代码并提交候选",
            work_item_total: 1,
            work_item_done: 0,
            workflow: {
              mode: "full",
              after_code: "merge",
              run_build: true,
              run_acceptance: true,
              release_mode: "inherit",
              deployment_binding_ids: null,
            },
            workflow_stages: ["start", "develop", "verify", "merge", "release"],
          },
        ],
        pending_approvals: [],
        config_needed: [],
        incident_actions: [],
        task_attentions: [
          {
            task_id: "task-del-1",
            delivery_id: "del-1",
            title: "简单小游戏框架请求",
            state: "active",
            version: 50,
            control_revision: 2,
            input_validity_revision: 1,
            input_status: "valid",
            attention: {
              kind: "cancelling",
              code: "task_cancelling",
              summary: "已收到取消请求，正在等待后台核对原有操作全部停止。",
              next_action: "等待后台核对完成",
            },
          },
          {
            task_id: "task-keep-3",
            delivery_id: null,
            title: "保留任务",
            state: "paused",
            version: 3,
            control_revision: 1,
            input_validity_revision: 1,
            input_status: "valid",
            attention: {
              kind: "paused",
              code: "task_paused",
              summary: "任务已暂停。",
              next_action: "恢复任务",
            },
          },
        ],
        human_tests: [
          {
            task_id: "task-del-1",
            delivery_id: "del-1",
            title: "简单小游戏框架请求",
            session_id: "ht-1",
            session_state: "awaiting_human",
            summary: "等待人工测试结论",
            next_action: "提交测试结论",
            can_conclude: true,
          },
        ],
      };

      const pruned = pruneDeletedTasksFromInbox(baseInbox, new Set(["task-del-1"]));
      expect(pruned).not.toBeNull();
      expect(pruned!.task_attentions.map(item => item.task_id)).toEqual(["task-keep-3"]);
      expect(pruned!.running_pipelines.map(item => item.task_id)).toEqual(["task-keep-2"]);
      expect(pruned!.human_tests).toEqual([]);
      // 移除了 1 条 task_attention + 1 条 human_test（pipeline 不计入 action_required_count）
      expect(pruned!.action_required_count).toBe(1);

      // 无命中或空集合时保持原引用
      expect(pruneDeletedTasksFromInbox(baseInbox, new Set(["task-other"]))).toBe(baseInbox);
      expect(pruneDeletedTasksFromInbox(baseInbox, new Set())).toBe(baseInbox);
      expect(pruneDeletedTasksFromInbox(null, new Set(["task-del-1"]))).toBeNull();
    });
  });
});
