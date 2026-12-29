import type {
  AgentSessionCumulativeUsage,
  AgentSessionMetrics,
  AgentSessionStreamFrame,
  AgentSessionStreamStatus,
  TaskAgentSessionSummary,
} from "../../types";
import { isSessionActiveState, parseRetrySummary } from "./sessionFormatters";
import type {
  SessionThreadState,
  SubagentEventFeedItem,
  ToolCallFeedItem,
  ToolCallStatus,
} from "./sessionThreadTypes";
import {
  applyTimelineItems,
  asDisplayKind,
  asToolStatus,
  finalizeStreamingDrafts,
  findMatchingUserMessageIndex,
  makeStepKey,
  mergeSubagentItem,
  prependTimelineItems,
} from "./sessionTimelineParser";

export {
  applyTimelineItems,
  hydrateStateFromCachedTail,
  makeStepKey,
  prependTimelineItems,
} from "./sessionTimelineParser";
export type { ApplyTimelineOptions, PrependTimelineMeta } from "./sessionTimelineParser";
export type {
  ActiveRequestMeta,
  AssistantTextFeedItem,
  ConversationFeedItem,
  SessionRetryNotice,
  SessionThreadState,
  StatusCardFeedItem,
  SteerMessageFeedItem,
  SubagentConflictItem,
  SubagentEventFeedItem,
  SystemNoticeFeedItem,
  ThinkingFeedItem,
  ToolCallFeedItem,
  ToolCallStatus,
  UserMessageFeedItem,
} from "./sessionThreadTypes";

const TERMINAL_RUN_STATES = new Set(["succeeded", "failed", "interrupted"]);

function extractTerminalRunIds(summary?: TaskAgentSessionSummary | null): string[] {
  if (!summary?.runs?.length) return [];
  return summary.runs.filter(run => TERMINAL_RUN_STATES.has(run.state)).map(run => run.run_id);
}

function isFiniteNonNeg(val: unknown): val is number {
  return typeof val === "number" && Number.isFinite(val) && val >= 0;
}

function isCumulativeUsageEqual(
  a: AgentSessionCumulativeUsage,
  b: AgentSessionCumulativeUsage,
): boolean {
  return (
    a.request_count === b.request_count
    && a.known_usage_request_count === b.known_usage_request_count
    && a.unknown_usage_request_count === b.unknown_usage_request_count
    && a.input_tokens === b.input_tokens
    && a.cached_input_tokens === b.cached_input_tokens
    && a.cache_write_tokens === b.cache_write_tokens
    && a.output_tokens === b.output_tokens
    && a.total_tokens === b.total_tokens
  );
}

/** 按 request_count / known_usage_request_count 单调递增合并会话累计用量，防旧快照回退。 */
export function mergeCumulativeUsage(
  prev?: AgentSessionCumulativeUsage | null,
  next?: AgentSessionCumulativeUsage | null,
): AgentSessionCumulativeUsage | null {
  if (!next) return prev ?? null;
  if (!prev) return next;
  if (isCumulativeUsageEqual(prev, next)) return prev;
  if (next.request_count > prev.request_count) return next;
  if (next.request_count < prev.request_count) return prev;
  if (next.known_usage_request_count > prev.known_usage_request_count) return next;
  if (next.known_usage_request_count < prev.known_usage_request_count) return prev;
  if (next.total_tokens >= prev.total_tokens) return next;
  return prev;
}

/** 从会话摘要提取完整的持久化指标与累计用量（优先 last_metrics，回退顶层兼容字段）。 */
export function extractSummaryMetrics(
  summary?: TaskAgentSessionSummary | null,
): AgentSessionMetrics | null {
  if (!summary) return null;
  const base = summary.last_metrics ?? null;
  const mergedUsage = mergeCumulativeUsage(base?.session_usage ?? null, summary.cumulative_usage ?? null);
  const out: AgentSessionMetrics = {
    ...(base ?? {}),
    live: false,
  };
  if (out.context_tokens == null && summary.last_context_tokens != null) {
    out.context_tokens = summary.last_context_tokens;
  }
  if (out.context_window_tokens == null && summary.last_context_window_tokens != null) {
    out.context_window_tokens = summary.last_context_window_tokens;
  }
  if (out.output_tps == null && summary.last_output_tps != null) {
    out.output_tps = summary.last_output_tps;
  }
  if (mergedUsage) {
    out.session_usage = mergedUsage;
  }

  const hasAnyValue =
    out.context_tokens != null
    || out.context_window_tokens != null
    || out.context_usage_ratio != null
    || out.input_tokens != null
    || out.cached_input_tokens != null
    || out.cache_write_tokens != null
    || out.output_tokens != null
    || out.ttft_ms != null
    || out.generation_ms != null
    || out.output_tps != null
    || (out.session_usage != null && out.session_usage.request_count > 0);
  return hasAnyValue ? out : null;
}

export function mergeMetrics(
  prev: AgentSessionMetrics,
  next?: AgentSessionMetrics | null,
): AgentSessionMetrics {
  if (!next) return prev;
  const out: AgentSessionMetrics = { ...prev };
  let changed = false;

  const setField = <K extends keyof AgentSessionMetrics>(key: K, value: AgentSessionMetrics[K]) => {
    if (out[key] !== value) {
      out[key] = value;
      changed = true;
    }
  };

  // 合并会话累计消耗（无论 live 与否均按单调递增规则更新）
  const nextUsage = mergeCumulativeUsage(prev.session_usage ?? null, next.session_usage ?? null);
  if (nextUsage !== (prev.session_usage ?? null)) {
    setField("session_usage", nextUsage);
  }

  // 流式实时心跳帧（live === true）：仅更新实时速率/耗时与 live 标记，绝不覆写上次已完成请求的精确 Token
  if (next.live === true) {
    setField("live", true);
    if (
      out.context_window_tokens == null
      && typeof next.context_window_tokens === "number"
      && Number.isFinite(next.context_window_tokens)
      && next.context_window_tokens > 0
    ) {
      setField("context_window_tokens", next.context_window_tokens);
    }
    for (const key of ["ttft_ms", "generation_ms", "output_tps"] as const) {
      const val = next[key];
      if (isFiniteNonNeg(val)) setField(key, val);
    }
    return changed ? out : prev;
  }

  // 持久化 / 已完成请求指标：清除流式实时标记并更新上下文窗口、精确用量明细与生成速率
  if (out.live === true || next.live === false) {
    setField("live", false);
  }

  if (
    typeof next.context_window_tokens === "number"
    && Number.isFinite(next.context_window_tokens)
    && next.context_window_tokens > 0
  ) {
    setField("context_window_tokens", next.context_window_tokens);
  }

  const hasExactInput = isFiniteNonNeg(next.input_tokens);
  const numericKeys = [
    "input_tokens",
    "cached_input_tokens",
    "cache_write_tokens",
    "output_tokens",
    "ttft_ms",
    "generation_ms",
    "output_tps",
  ] as const;

  for (const key of numericKeys) {
    const val = next[key];
    if (isFiniteNonNeg(val)) {
      setField(key, val);
    } else if (hasExactInput && val === null && (key === "cached_input_tokens" || key === "cache_write_tokens")) {
      setField(key, null);
    }
  }

  if (isFiniteNonNeg(next.context_tokens)) {
    setField("context_tokens", next.context_tokens);
    if (isFiniteNonNeg(next.context_usage_ratio)) {
      setField("context_usage_ratio", next.context_usage_ratio);
    } else if (out.context_window_tokens && out.context_window_tokens > 0) {
      setField("context_usage_ratio", next.context_tokens / out.context_window_tokens);
    }
  } else if (isFiniteNonNeg(next.context_usage_ratio)) {
    setField("context_usage_ratio", next.context_usage_ratio);
  } else if (
    isFiniteNonNeg(out.context_tokens)
    && out.context_window_tokens
    && out.context_window_tokens > 0
    && out.context_usage_ratio == null
  ) {
    setField("context_usage_ratio", out.context_tokens / out.context_window_tokens);
  }

  return changed ? out : prev;
}

export function buildInitialThreadState(
  sessionSummary?: TaskAgentSessionSummary | null,
  sessionId?: string,
): SessionThreadState {
  const initialMetrics = mergeMetrics({}, extractSummaryMetrics(sessionSummary));
  const latestRun = sessionSummary?.runs?.at(-1) ?? null;
  return {
    sessionId: sessionSummary?.session_id ?? sessionId ?? "",
    sessionState: sessionSummary?.state ?? "idle",
    activeRunId: latestRun?.run_id ?? null,
    requestCount: latestRun?.request_count ?? 0,
    cursor: 0,
    lastAppliedSeq: 0,
    earliestTurnSeq: null,
    lastTurnSeq: 0,
    hasOlder: false,
    prependSeq: 0,
    items: [],
    pendingInputs: [],
    metrics: initialMetrics,
    isStreamingMetrics: false,
    currentRequest: sessionSummary?.policy
      ? {
          requestSequence: null,
          requestRecordId: null,
          modelName: sessionSummary.policy.model_name,
          apiProtocol: sessionSummary.policy.api_protocol,
          reasoningEffort: sessionSummary.policy.reasoning_effort,
          serviceTier: sessionSummary.policy.service_tier,
        }
      : null,
    retryNotice: null,
    statusHint: null,
    streamTruncated: false,
    terminalRunIds: extractTerminalRunIds(sessionSummary),
    timelineRunIds: [],
  };
}

export function syncSessionSummary(
  state: SessionThreadState,
  summary?: TaskAgentSessionSummary | null,
): SessionThreadState {
  if (!summary || (state.sessionId && summary.session_id !== state.sessionId)) return state;
  // 流式生成中收到摘要轮询时，不提前抹掉正在显示的实时生成速率，仅更新精确上下文与累计消耗
  const incomingSummaryMetrics = extractSummaryMetrics(summary);
  let nextMetrics = state.metrics;
  if (incomingSummaryMetrics) {
    if (state.isStreamingMetrics) {
      const merged = mergeMetrics(state.metrics, incomingSummaryMetrics);
      nextMetrics = {
        ...merged,
        live: true,
        ttft_ms: state.metrics.ttft_ms ?? merged.ttft_ms,
        generation_ms: state.metrics.generation_ms ?? merged.generation_ms,
        output_tps: state.metrics.output_tps ?? merged.output_tps,
      };
    } else {
      nextMetrics = mergeMetrics(state.metrics, incomingSummaryMetrics);
    }
  }

  const incomingTerminals = extractTerminalRunIds(summary);
  const addedTerminals = incomingTerminals.some(id => !state.terminalRunIds.includes(id));
  const nextTerminalRunIds = addedTerminals
    ? Array.from(new Set([...state.terminalRunIds, ...incomingTerminals]))
    : state.terminalRunIds;
  const active = isSessionActiveState(summary.state);
  const nextIsStreaming = active ? state.isStreamingMetrics : false;
  if (!active && nextMetrics.live === true) {
    nextMetrics = { ...nextMetrics, live: false };
  }

  if (
    state.sessionState === summary.state
    && nextMetrics === state.metrics
    && nextTerminalRunIds === state.terminalRunIds
    && nextIsStreaming === state.isStreamingMetrics
  ) {
    return state;
  }

  return {
    ...state,
    sessionState: summary.state,
    metrics: nextMetrics,
    isStreamingMetrics: nextIsStreaming,
    terminalRunIds: nextTerminalRunIds,
  };
}

export function applyStreamFrame(
  state: SessionThreadState,
  frame: AgentSessionStreamFrame,
): SessionThreadState {
  if (state.sessionId && frame.session_id !== state.sessionId) return state;
  if (frame.seq <= state.lastAppliedSeq) return state;

  const base: SessionThreadState = {
    ...state,
    sessionId: state.sessionId || frame.session_id,
    lastAppliedSeq: frame.seq,
    cursor: Math.max(state.cursor, frame.seq),
    activeRunId: frame.run_id ?? state.activeRunId,
  };
  const isHistoricalArchivedRun = Boolean(
    frame.run_id && state.terminalRunIds.includes(frame.run_id) && state.timelineRunIds.includes(frame.run_id),
  );

  switch (frame.kind) {
    case "request_started": {
      const retry = parseRetrySummary(frame.summary);
      if (retry) return { ...base, retryNotice: { ...retry, createdAt: frame.created_at } };
      return {
        ...base,
        items: finalizeStreamingDrafts(state.items),
        retryNotice: null,
        statusHint: null,
        currentRequest: {
          requestSequence: frame.request_sequence ?? state.currentRequest?.requestSequence ?? null,
          requestRecordId: frame.request_record_id ?? null,
          modelName: frame.model_name ?? state.currentRequest?.modelName ?? null,
          apiProtocol: frame.api_protocol ?? state.currentRequest?.apiProtocol ?? null,
          reasoningEffort: frame.reasoning_effort ?? state.currentRequest?.reasoningEffort ?? null,
          serviceTier: frame.service_tier ?? state.currentRequest?.serviceTier ?? null,
        },
      };
    }

    case "thinking_delta":
    case "text_delta": {
      if (!frame.text || isHistoricalArchivedRun) return base;
      const targetKind = frame.kind === "thinking_delta" ? "thinking" : "assistant_text";
      const reqSeq = frame.request_sequence ?? state.currentRequest?.requestSequence ?? null;
      const partIndex =
        typeof frame.part_index === "number" && Number.isFinite(frame.part_index) && frame.part_index >= 0
          ? Math.trunc(frame.part_index)
          : null;
      const runId = frame.run_id ?? state.activeRunId ?? null;
      const stepKey = makeStepKey(runId, reqSeq, targetKind, partIndex);

      // 若该步骤已由时间线归档，直接丢弃迟到 delta，仅推进游标
      if (stepKey && state.items.some(item => item.key === stepKey && item.source === "timeline")) {
        return base;
      }

      let items = finalizeStreamingDrafts(state.items, {
        onlyKind: targetKind === "thinking" ? "assistant_text" : "thinking",
      });
      const last = items[items.length - 1];
      const matchesLast = Boolean(
        last
        && last.source === "stream"
        && last.kind === targetKind
        && last.streaming
        && last.runId === runId
        && (stepKey
          ? last.key === stepKey
          : (last.requestSequence ?? null) === reqSeq && (last.partIndex ?? null) === partIndex),
      );

      if (matchesLast && last && (last.kind === "thinking" || last.kind === "assistant_text")) {
        items = items.slice();
        items[items.length - 1] = { ...last, text: last.text + frame.text, seq: frame.seq };
      } else {
        const existingStreamIdx = stepKey
          ? items.findIndex(item => item.key === stepKey && item.source === "stream" && item.kind === targetKind)
          : -1;
        if (existingStreamIdx >= 0) {
          const prev = items[existingStreamIdx];
          if (prev.kind === "thinking" || prev.kind === "assistant_text") {
            items = finalizeStreamingDrafts(items).slice();
            items[existingStreamIdx] = { ...prev, text: prev.text + frame.text, seq: frame.seq, streaming: true };
          }
        } else {
          items = [
            ...finalizeStreamingDrafts(items),
            {
              kind: targetKind,
              key: stepKey ?? `stream-${targetKind}:${runId ?? "session"}:${frame.seq}`,
              source: "stream",
              seq: frame.seq,
              runId,
              requestSequence: reqSeq,
              partIndex,
              text: frame.text,
              streaming: true,
              createdAt: frame.created_at,
            },
          ];
        }
      }
      return { ...base, items, retryNotice: null, statusHint: null };
    }

    case "tool_call":
    case "tool_result": {
      const toolCallId = frame.tool_call_id ?? `stream-tool-${frame.seq}`;
      const existingIdx = state.items.findIndex(item => item.kind === "tool_call" && item.toolCallId === toolCallId);

      // 若该工具调用已由时间线归档至终态，不回退也不重复插入
      if (existingIdx >= 0) {
        const prev = state.items[existingIdx] as ToolCallFeedItem;
        if (prev.source === "timeline" && (prev.toolStatus === "returned" || prev.toolStatus === "retry")) {
          return base;
        }
      }

      const items = finalizeStreamingDrafts(state.items).slice();
      const fallbackStatus: ToolCallStatus = frame.kind === "tool_result" ? "returned" : "executing";

      if (existingIdx >= 0) {
        const prev = items[existingIdx] as ToolCallFeedItem;
        items[existingIdx] = {
          ...prev,
          seq: frame.seq,
          runId: frame.run_id ?? prev.runId,
          toolName: frame.tool_name ?? prev.toolName,
          action: frame.action ?? prev.action,
          displayKind: frame.display_kind ? asDisplayKind(frame.display_kind) : prev.displayKind,
          toolStatus: asToolStatus(frame.tool_status, frame.kind === "tool_result" ? "returned" : prev.toolStatus),
          operationId: frame.operation_id ?? prev.operationId,
          summary: frame.summary ?? prev.summary,
          argumentsSummary: frame.arguments_summary ?? prev.argumentsSummary,
          outputSummary: frame.output_summary ?? prev.outputSummary,
          hasFullIo: Boolean(frame.has_full_io) || prev.hasFullIo,
          durationMs: frame.duration_ms ?? prev.durationMs,
          ok: typeof frame.ok === "boolean" ? frame.ok : prev.ok,
        };
      } else {
        items.push({
          kind: "tool_call",
          key: `tool:${toolCallId}`,
          source: "stream",
          seq: frame.seq,
          runId: frame.run_id ?? state.activeRunId ?? null,
          toolCallId,
          toolName: frame.tool_name ?? frame.action ?? "tool",
          action: frame.action ?? null,
          displayKind: asDisplayKind(frame.display_kind),
          toolStatus: asToolStatus(frame.tool_status, fallbackStatus),
          operationId: frame.operation_id ?? null,
          summary: frame.summary ?? null,
          argumentsSummary: frame.arguments_summary ?? null,
          outputSummary: frame.output_summary ?? null,
          hasFullIo: Boolean(frame.has_full_io),
          durationMs: frame.duration_ms ?? null,
          ok: typeof frame.ok === "boolean" ? frame.ok : null,
          createdAt: frame.created_at,
        });
      }
      return { ...base, items, retryNotice: null, statusHint: null };
    }

    case "user_message": {
      const items = finalizeStreamingDrafts(state.items).slice();
      const text = frame.text ?? "";
      const inputId = frame.input_id ?? null;
      const runId = frame.run_id ?? state.activeRunId ?? null;
      const isSteer = frame.input_mode === "steer";
      const targetKind = isSteer ? "steer_message" : "user_message";

      if (text && findMatchingUserMessageIndex(items, targetKind, inputId, runId, text) < 0) {
        items.push(
          isSteer
            ? {
                kind: "steer_message",
                key: inputId ? `input:${inputId}` : `stream-steer:${frame.seq}`,
                source: "stream",
                seq: frame.seq,
                runId,
                inputId,
                text,
                senderKind: "human",
                interruptStreaming: false,
                createdAt: frame.created_at,
              }
            : {
                kind: "user_message",
                key: inputId ? `input:${inputId}` : `stream-user:${frame.seq}`,
                source: "stream",
                seq: frame.seq,
                runId,
                inputId,
                text,
                senderKind: "human",
                mode: frame.input_mode ?? null,
                createdAt: frame.created_at,
              },
        );
      }
      const pendingInputs = inputId ? state.pendingInputs.filter(item => item.input_id !== inputId) : state.pendingInputs;
      return { ...base, items, pendingInputs };
    }

    case "input_queue":
      return { ...base, pendingInputs: Array.isArray(frame.pending_inputs) ? frame.pending_inputs : state.pendingInputs };

    case "subagent": {
      const items = finalizeStreamingDrafts(state.items).slice();
      const childSessionId = frame.child_session_id ?? "";
      const incoming: SubagentEventFeedItem = {
        kind: "subagent_event",
        key: childSessionId ? `subagent:${childSessionId}` : `stream-subagent:${frame.seq}`,
        source: "stream",
        seq: frame.seq,
        runId: frame.run_id ?? state.activeRunId ?? null,
        toolCallId: frame.tool_call_id ?? null,
        childSessionId,
        event: "updated",
        title: frame.child_title ?? null,
        accessMode: null,
        state: frame.child_state ?? null,
        branch: null,
        summary: frame.summary ?? null,
        changedFiles: [],
        integratedCommit: null,
        conflicts: [],
        reason: null,
        createdAt: frame.created_at,
      };
      const idx = childSessionId
        ? items.findIndex(item => item.kind === "subagent_event" && item.childSessionId === childSessionId)
        : -1;
      if (idx >= 0) items[idx] = mergeSubagentItem(items[idx] as SubagentEventFeedItem, incoming);
      else items.push(incoming);
      return { ...base, items };
    }

    case "metrics": {
      const nextMetrics = mergeMetrics(state.metrics, frame.metrics);
      const isStreamingMetrics = frame.metrics ? frame.metrics.live === true : state.isStreamingMetrics;
      return { ...base, metrics: nextMetrics, isStreamingMetrics };
    }

    case "status": {
      const nextSessionState = frame.session_state ?? state.sessionState;
      const active = isSessionActiveState(nextSessionState);
      const allThreeEmpty = !frame.session_state && !frame.summary && !frame.text;
      const statusHint = allThreeEmpty ? "正在整理本轮结论" : (frame.summary || frame.text || state.statusHint);
      const nextMetrics = !active && state.metrics.live === true
        ? { ...state.metrics, live: false }
        : state.metrics;
      return {
        ...base,
        sessionState: nextSessionState,
        statusHint,
        metrics: nextMetrics,
        isStreamingMetrics: active ? state.isStreamingMetrics : false,
        items: active ? state.items : finalizeStreamingDrafts(state.items),
      };
    }

    case "truncated":
      return { ...base, streamTruncated: true };

    default:
      return base;
  }
}

export function applyStreamStatus(
  state: SessionThreadState,
  status: AgentSessionStreamStatus,
): SessionThreadState {
  if (state.sessionId && status.session_id !== state.sessionId) return state;
  const active = isSessionActiveState(status.state);
  let nextMetrics = mergeMetrics(state.metrics, status.metrics);
  const nextIsStreaming = active
    ? (status.metrics ? status.metrics.live === true : state.isStreamingMetrics)
    : false;
  if (!active && nextMetrics.live === true) {
    nextMetrics = { ...nextMetrics, live: false };
  }
  return {
    ...state,
    sessionId: state.sessionId || status.session_id,
    sessionState: status.state,
    activeRunId: status.run_id ?? state.activeRunId,
    requestCount: Math.max(state.requestCount, status.request_count ?? 0),
    cursor: Math.max(state.cursor, status.cursor ?? 0),
    pendingInputs: Array.isArray(status.pending_inputs) ? status.pending_inputs : state.pendingInputs,
    metrics: nextMetrics,
    isStreamingMetrics: nextIsStreaming,
    items: active ? state.items : finalizeStreamingDrafts(state.items),
    retryNotice: active ? state.retryNotice : null,
    statusHint: active ? state.statusHint : null,
  };
}
