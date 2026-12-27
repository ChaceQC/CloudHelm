import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import {
  parseRetrySummary,
  reduceAgentStreamChunks,
} from "../components/AgentRunLiveStream";
import {
  appendChunk,
  createAccumulator,
  mergeLiveAndPersistedSegments,
  snapshotLive,
  type ToolFeedSegment,
} from "../components/agent-stream/streamReducer";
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
import type { AppNavigation } from "../lib/navigation";
import { INITIAL_DOMAIN_REVS } from "../lib/syncDomains";
import type {
  AgentRunDetail,
  AgentRunStreamChunk,
  IncidentDetailView,
  IncidentResponseItemView,
  IncidentView,
  RestartListView,
  RestartOperationView,
} from "../types";
import type { Hub } from "../useHub";

function createChunk(partial: Partial<AgentRunStreamChunk> & Pick<AgentRunStreamChunk, "seq" | "kind">): AgentRunStreamChunk {
  return {
    schema_revision: "agent-stream-r1",
    run_id: "run-001",
    created_at: "2026-12-28T02:00:00Z",
    ...partial,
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
      display_name: "林清",
      session_id: "sess-01",
      expires_at: "2026-12-28T10:00:00Z",
    },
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
    connect: vi.fn(async () => {}),
    loginPassword: vi.fn(async () => ({ ok: true })),
    loginPairing: vi.fn(async () => ({ ok: true })),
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
  describe("Agent 流增量归并工具调用与结果去重", () => {
    it("增量归并工具调用与返回结果、忽略重复 seq 并纠正乱序分片", () => {
      const acc = createAccumulator();

      // 第 1 次模型请求启动与思维链/正文分片
      expect(
        appendChunk(
          acc,
          createChunk({
            seq: 1,
            kind: "request_started",
            request_sequence: 1,
            model_name: "gpt-5.4",
            api_protocol: "openai_responses",
          }),
        ),
      ).toBe(true);

      // 故意乱序：seq 4 先于 seq 2、3 到达
      expect(
        appendChunk(
          acc,
          createChunk({
            seq: 4,
            kind: "tool_result",
            tool_call_id: "call-read-01",
            tool_name: "read_workspace_file",
            tool_status: "returned",
            output_summary: "已读取 128 行配置",
            summary: "读取工作区文件",
            duration_ms: 85,
            ok: true,
          }),
        ),
      ).toBe(true);

      expect(
        appendChunk(
          acc,
          createChunk({
            seq: 2,
            kind: "thinking_delta",
            text: "先检查环境配置。",
          }),
        ),
      ).toBe(true);

      expect(
        appendChunk(
          acc,
          createChunk({
            seq: 3,
            kind: "tool_call",
            tool_call_id: "call-read-01",
            tool_name: "read_workspace_file",
            tool_status: "executing",
            arguments_summary: "{\"path\":\"compose.yaml\"}",
            summary: "读取工作区文件",
          }),
        ),
      ).toBe(true);

      // 重复到达的 seq 3 必须被去重丢弃
      expect(
        appendChunk(
          acc,
          createChunk({
            seq: 3,
            kind: "tool_call",
            tool_call_id: "call-read-01",
            tool_name: "read_workspace_file",
            summary: "读取工作区文件",
          }),
        ),
      ).toBe(false);

      expect(
        appendChunk(
          acc,
          createChunk({
            seq: 5,
            kind: "request_completed",
            input_tokens: 1200,
            output_tokens: 300,
            cached_input_tokens: 400,
          }),
        ),
      ).toBe(true);

      const live = snapshotLive(acc);
      expect(live.chunkCount).toBe(5);
      expect(live.thinkingText).toBe("先检查环境配置。");
      expect(live.tokens).toEqual({
        inputTokens: 1200,
        outputTokens: 300,
        cachedInputTokens: 400,
        requestCount: 1,
      });

      // 工具调用与工具返回归并为单条 ToolFeedSegment，且相同摘要只保留一条
      const toolSegments = live.segments.filter(
        (seg): seg is ToolFeedSegment => seg.kind === "tool",
      );
      expect(toolSegments).toHaveLength(1);
      expect(toolSegments[0]).toMatchObject({
        toolCallId: "call-read-01",
        toolName: "read_workspace_file",
        toolStatus: "returned",
        argumentsSummary: "{\"path\":\"compose.yaml\"}",
        outputSummary: "已读取 128 行配置",
        durationMs: 85,
        ok: true,
        completed: true,
        summaries: ["读取工作区文件"],
      });

      // 结合持久化 tool_timeline 合并：同 tool_call_id 去重，仅持久化的工具项补充追加
      const runDetail: AgentRunDetail = {
        run_id: "run-001",
        state: "succeeded",
        request_count: 1,
        reserved_cost: "0.02",
        created_at: "2026-12-28T02:00:00Z",
        started_at: "2026-12-28T02:00:01Z",
        deadline_at: null,
        tool_protocol_revision: "named-r6",
        reason_code: null,
        handoff_summary: null,
        work_item_id: "wi-01",
        work_item_revision: 1,
        session_id: "sess-agent-01",
        outcome: "submitted",
        tool_timeline: [
          {
            kind: "call",
            tool_call_id: "call-read-01",
            tool_name: "read_workspace_file",
            call_run_id: "run-001",
            operation_id: null,
            summary: "读取工作区文件",
            arguments_summary: "{\"path\":\"compose.yaml\"}",
            output_summary: null,
            duration_ms: null,
            ok: null,
          },
          {
            kind: "return",
            tool_call_id: "call-read-01",
            tool_name: "read_workspace_file",
            call_run_id: "run-001",
            operation_id: "op-file-01",
            summary: "持久化校验完成",
            arguments_summary: null,
            output_summary: "已读取 128 行配置",
            duration_ms: 85,
            ok: true,
          },
          {
            kind: "return",
            tool_call_id: "call-check-02",
            tool_name: "run_unit_tests",
            call_run_id: "run-001",
            operation_id: "op-test-02",
            summary: "全部 12 项单测通过",
            arguments_summary: "{\"suite\":\"unit\"}",
            output_summary: "12 passed",
            duration_ms: 1450,
            ok: true,
          },
        ],
        requests: [],
        evidence_refs: [],
        handoff: null,
        truncated: false,
        task_id: "task-demo-01",
        workspace_id: "ws-01",
        input_set_ref: {
          kind: "input_set",
          object_id: "input-01",
          revision: "1",
          authority: "hub",
          digest: "sha256:input01",
          digest_algorithm: "sha256",
        },
        waits: [],
        operation_ids: [],
        verification_report_id: null,
      };

      const merged = mergeLiveAndPersistedSegments(live.segments, runDetail);
      const mergedTools = merged.filter((seg): seg is ToolFeedSegment => seg.kind === "tool");
      expect(mergedTools).toHaveLength(2);
      expect(mergedTools[0]).toMatchObject({
        toolCallId: "call-read-01",
        operationId: "op-file-01",
        summaries: ["读取工作区文件", "持久化校验完成"],
        completed: true,
      });
      expect(mergedTools[1]).toMatchObject({
        toolCallId: "call-check-02",
        toolName: "run_unit_tests",
        outputSummary: "12 passed",
        completed: true,
      });
    });

    it("AgentRunLiveStream 导出的 reduceAgentStreamChunks 与 parseRetrySummary 正确解析重试与交接标记", () => {
      const retry429 = parseRetrySummary("model_request_retry:http_429:2/5:3000");
      expect(retry429).toEqual({
        reason: "http_429",
        reasonLabel: "模型接口限流 (429)",
        attempt: 2,
        maxAttempts: 5,
        delayMs: 3000,
      });

      const retryTimeout = parseRetrySummary("model_request_retry:read_timeout:1/3:1500");
      expect(retryTimeout?.reasonLabel).toBe("等待模型响应超时");
      expect(parseRetrySummary("普通请求说明")).toBeNull();

      const reduced = reduceAgentStreamChunks([
        createChunk({ seq: 1, kind: "request_started", request_sequence: 1, model_name: "gpt-5.4" }),
        createChunk({ seq: 2, kind: "text_delta", text: "第一段输出" }),
        createChunk({
          seq: 3,
          kind: "request_started",
          summary: "model_request_retry:http_503:1/4:2000",
        }),
        createChunk({ seq: 4, kind: "request_started", request_sequence: 2, model_name: "gpt-5.4" }),
        createChunk({ seq: 5, kind: "text_delta", text: "第二段输出" }),
        createChunk({ seq: 6, kind: "handoff_started" }),
        createChunk({ seq: 7, kind: "truncated" }),
      ]);

      expect(reduced.outputText).toContain("第一段输出");
      expect(reduced.outputText).toContain("第 2 次流式请求");
      expect(reduced.outputText).toContain("第二段输出");
      expect(reduced.latestRequest?.request_sequence).toBe(2);
      expect(reduced.handoffStarted).toBe(true);
      expect(reduced.truncated).toBe(true);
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
});
