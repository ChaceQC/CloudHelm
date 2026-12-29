import type {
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
  mergeSubagentItem,
} from "./sessionTimelineParser";

export { applyTimelineItems } from "./sessionTimelineParser";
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

export function mergeMetrics(
  prev: AgentSessionMetrics,
  next?: AgentSessionMetrics | null,
): AgentSessionMetrics {
  if (!next) return prev;
  const out: AgentSessionMetrics = { ...prev };
  const hasPrevExactContext = prev.context_tokens != null && prev.input_tokens != null;
  const hasNextExactUsage = next.input_tokens != null || next.output_tokens != null;
  let changed = false;

  const setField = <K extends keyof AgentSessionMetrics>(key: K, value: AgentSessionMetrics[K]) => {
    if (out[key] !== value) {
      out[key] = value;
      changed = true;
    }
  };

  const numericKeys = [
    "input_tokens",
    "cached_input_tokens",
    "output_tokens",
    "ttft_ms",
    "generation_ms",
    "output_tps",
  ] as const;

  if (typeof next.context_window_tokens === "number" && Number.isFinite(next.context_window_tokens) && next.context_window_tokens > 0) {
    setField("context_window_tokens", next.context_window_tokens);
  }
  for (const key of numericKeys) {
    const val = next[key];
    if (typeof val === "number" && Number.isFinite(val)) setField(key, val);
  }
  // 防止流中不含精确用量的估算值覆盖已落盘的精确 context_tokens
  if (typeof next.context_tokens === "number" && Number.isFinite(next.context_tokens)) {
    if (!hasPrevExactContext || hasNextExactUsage) {
      setField("context_tokens", next.context_tokens);
      if (typeof next.context_usage_ratio === "number" && Number.isFinite(next.context_usage_ratio)) {
        setField("context_usage_ratio", next.context_usage_ratio);
      } else if (out.context_window_tokens && out.context_window_tokens > 0) {
        setField("context_usage_ratio", next.context_tokens / out.context_window_tokens);
      }
    }
  } else if (
    typeof next.context_usage_ratio === "number"
    && Number.isFinite(next.context_usage_ratio)
    && (!hasPrevExactContext || hasNextExactUsage)
  ) {
    setField("context_usage_ratio", next.context_usage_ratio);
  }
  return changed ? out : prev;
}

export function buildInitialThreadState(
  sessionSummary?: TaskAgentSessionSummary | null,
  sessionId?: string,
): SessionThreadState {
  const initialMetrics: AgentSessionMetrics = {};
  if (sessionSummary?.last_context_tokens != null) initialMetrics.context_tokens = sessionSummary.last_context_tokens;
  if (sessionSummary?.last_context_window_tokens != null) {
    initialMetrics.context_window_tokens = sessionSummary.last_context_window_tokens;
  }
  if (initialMetrics.context_tokens != null && initialMetrics.context_window_tokens && initialMetrics.context_window_tokens > 0) {
    initialMetrics.context_usage_ratio = initialMetrics.context_tokens / initialMetrics.context_window_tokens;
  }
  if (sessionSummary?.last_output_tps != null) initialMetrics.output_tps = sessionSummary.last_output_tps;

  const latestRun = sessionSummary?.runs?.at(-1) ?? null;
  return {
    sessionId: sessionSummary?.session_id ?? sessionId ?? "",
    sessionState: sessionSummary?.state ?? "idle",
    activeRunId: latestRun?.run_id ?? null,
    requestCount: latestRun?.request_count ?? 0,
    cursor: 0,
    lastAppliedSeq: 0,
    lastTurnSeq: 0,
    items: [],
    pendingInputs: [],
    metrics: initialMetrics,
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
  const nextMetrics = mergeMetrics(state.metrics, {
    context_tokens: summary.last_context_tokens,
    context_window_tokens: summary.last_context_window_tokens,
    output_tps: summary.last_output_tps,
  });
  const incomingTerminals = extractTerminalRunIds(summary);
  const addedTerminals = incomingTerminals.some(id => !state.terminalRunIds.includes(id));
  const nextTerminalRunIds = addedTerminals
    ? Array.from(new Set([...state.terminalRunIds, ...incomingTerminals]))
    : state.terminalRunIds;

  if (
    state.sessionState === summary.state
    && nextMetrics === state.metrics
    && nextTerminalRunIds === state.terminalRunIds
  ) {
    return state;
  }

  return {
    ...state,
    sessionState: summary.state,
    metrics: nextMetrics,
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
      const runId = frame.run_id ?? state.activeRunId ?? null;
      let items = finalizeStreamingDrafts(state.items, {
        onlyKind: targetKind === "thinking" ? "assistant_text" : "thinking",
      });
      const last = items[items.length - 1];
      if (last && last.source === "stream" && last.kind === targetKind && last.streaming && last.runId === runId && (last.requestSequence ?? null) === reqSeq) {
        items = items.slice();
        items[items.length - 1] = { ...last, text: last.text + frame.text, seq: frame.seq };
      } else {
        items = [
          ...finalizeStreamingDrafts(items),
          {
            kind: targetKind,
            key: `stream-${targetKind}:${runId ?? "session"}:${frame.seq}`,
            source: "stream",
            seq: frame.seq,
            runId,
            requestSequence: reqSeq,
            text: frame.text,
            streaming: true,
            createdAt: frame.created_at,
          },
        ];
      }
      return { ...base, items, retryNotice: null, statusHint: null };
    }

    case "tool_call":
    case "tool_result": {
      const items = finalizeStreamingDrafts(state.items).slice();
      const toolCallId = frame.tool_call_id ?? `stream-tool-${frame.seq}`;
      const existingIdx = items.findIndex(item => item.kind === "tool_call" && item.toolCallId === toolCallId);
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

    case "metrics":
      return { ...base, metrics: mergeMetrics(state.metrics, frame.metrics) };

    case "status": {
      const nextSessionState = frame.session_state ?? state.sessionState;
      const allThreeEmpty = !frame.session_state && !frame.summary && !frame.text;
      const statusHint = allThreeEmpty ? "正在整理本轮结论" : (frame.summary || frame.text || state.statusHint);
      return {
        ...base,
        sessionState: nextSessionState,
        statusHint,
        items: isSessionActiveState(nextSessionState) ? state.items : finalizeStreamingDrafts(state.items),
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
  return {
    ...state,
    sessionId: state.sessionId || status.session_id,
    sessionState: status.state,
    activeRunId: status.run_id ?? state.activeRunId,
    requestCount: Math.max(state.requestCount, status.request_count ?? 0),
    cursor: Math.max(state.cursor, status.cursor ?? 0),
    pendingInputs: Array.isArray(status.pending_inputs) ? status.pending_inputs : state.pendingInputs,
    metrics: mergeMetrics(state.metrics, status.metrics),
    items: active ? state.items : finalizeStreamingDrafts(state.items),
    retryNotice: active ? state.retryNotice : null,
    statusHint: active ? state.statusHint : null,
  };
}
