import type { AgentRunDetail } from "../../hub-contract.generated";
import type { AgentRunStreamChunk } from "../../types";
import {
  parseRetrySummary,
  type FeedSegment,
  type LiveSnapshot,
  type ReducedAgentStream,
  type StreamAccumulator,
  type ToolFeedSegment,
} from "./streamTypes";

export {
  buildWaitingPlaceholder,
  computeRunStreamStats,
  formatDurationMs,
  isTerminalRunState,
  parseRetrySummary,
  TOOL_STATUS_LABELS,
  type FeedSegment,
  type LiveSnapshot,
  type ParsedRetrySummary,
  type ReducedAgentStream,
  type RunStreamStats,
  type StreamAccumulator,
  type StreamFilterKind,
  type ToolFeedSegment,
} from "./streamTypes";

interface PersistedToolInfo {
  toolCallId: string;
  toolName: string;
  argumentsSummary: string | null;
  outputSummary: string | null;
  durationMs: number | null;
  ok: boolean | null;
  operationId: string | null;
  summaries: string[];
  eventKinds: ("call" | "return" | "retry")[];
  completed: boolean;
}

const TOOL_EVENT_LABELS = { call: "调用", return: "返回", retry: "重试" } as const;

function pushUniqueSummary(list: string[], value?: string | null): void {
  if (value && !list.includes(value)) list.push(value);
}

function resetReducedFields(acc: StreamAccumulator): void {
  acc.thinkingText = "";
  acc.outputText = "";
  acc.pendingThinkingSep = null;
  acc.pendingOutputSep = null;
  acc.latestRequest = null;
  acc.steps = [];
  acc.segments = [];
  acc.toolSegmentIndex.clear();
  acc.truncated = false;
  acc.handoffStarted = false;
  acc.tokens = { inputTokens: 0, outputTokens: 0, cachedInputTokens: 0, requestCount: 0 };
}

function applyChunk(acc: StreamAccumulator, chunk: AgentRunStreamChunk): void {
  if ((chunk.kind === "thinking_delta" || chunk.kind === "reasoning_delta") && chunk.text) {
    if (acc.pendingThinkingSep) {
      acc.thinkingText += acc.pendingThinkingSep;
      acc.pendingThinkingSep = null;
    }
    acc.thinkingText += chunk.text;
    const last = acc.segments[acc.segments.length - 1];
    if (last && last.kind === "thinking") last.text += chunk.text;
    else acc.segments.push({ kind: "thinking", key: `think:${chunk.seq}`, seq: chunk.seq, text: chunk.text });
    return;
  }
  if (chunk.kind === "text_delta" && chunk.text) {
    if (acc.pendingOutputSep) {
      acc.outputText += acc.pendingOutputSep;
      acc.pendingOutputSep = null;
    }
    acc.outputText += chunk.text;
    const last = acc.segments[acc.segments.length - 1];
    if (last && last.kind === "text") last.text += chunk.text;
    else acc.segments.push({ kind: "text", key: `text:${chunk.seq}`, seq: chunk.seq, text: chunk.text });
    return;
  }
  if (chunk.kind === "request_started") {
    const retry = parseRetrySummary(chunk.summary);
    acc.steps.push(chunk);
    if (retry) {
      acc.segments.push({ kind: "retry", key: `retry:${chunk.seq}`, seq: chunk.seq, ...retry });
      return;
    }
    const seqLabel = `\n\n--- 第 ${chunk.request_sequence ?? "?"} 次流式请求 ---\n`;
    if (acc.thinkingText.length > 0) acc.pendingThinkingSep = seqLabel;
    if (acc.outputText.length > 0) acc.pendingOutputSep = seqLabel;
    acc.latestRequest = chunk;
    acc.segments.push({
      kind: "request",
      key: `req:${chunk.seq}`,
      seq: chunk.seq,
      requestSequence: chunk.request_sequence ?? null,
      modelName: chunk.model_name ?? null,
      apiProtocol: chunk.api_protocol ?? null,
    });
    return;
  }
  if (chunk.kind === "request_completed") {
    acc.tokens.requestCount += 1;
    if (chunk.input_tokens) acc.tokens.inputTokens += chunk.input_tokens;
    if (chunk.output_tokens) acc.tokens.outputTokens += chunk.output_tokens;
    if (chunk.cached_input_tokens) acc.tokens.cachedInputTokens += chunk.cached_input_tokens;
    return;
  }
  if (chunk.kind === "tool_call" || chunk.kind === "tool_result" || chunk.kind === "tool_deferred") {
    acc.steps.push(chunk);
    const callId = chunk.tool_call_id ?? null;
    const existingIdx = callId ? acc.toolSegmentIndex.get(callId) : undefined;
    let target: ToolFeedSegment;
    if (existingIdx !== undefined && acc.segments[existingIdx]?.kind === "tool") {
      target = acc.segments[existingIdx] as ToolFeedSegment;
    } else {
      target = {
        kind: "tool",
        key: callId ? `tool:${callId}` : `tool-seq:${chunk.seq}`,
        seq: chunk.seq,
        toolCallId: callId,
        toolName: chunk.tool_name ?? "tool",
        toolStatus: chunk.tool_status ?? (chunk.kind === "tool_result" ? "returned" : chunk.kind === "tool_deferred" ? "deferred" : "executing"),
        argumentsSummary: null,
        outputSummary: null,
        durationMs: null,
        ok: null,
        operationId: null,
        summaries: [],
        completed: false,
      };
      if (callId) acc.toolSegmentIndex.set(callId, acc.segments.length);
      acc.segments.push(target);
    }
    if (chunk.tool_name) target.toolName = chunk.tool_name;
    if (chunk.tool_status) target.toolStatus = chunk.tool_status;
    else if (chunk.kind === "tool_deferred") target.toolStatus = "deferred";
    if (chunk.arguments_summary) target.argumentsSummary = chunk.arguments_summary;
    if (chunk.output_summary) target.outputSummary = chunk.output_summary;
    if (chunk.duration_ms != null) target.durationMs = chunk.duration_ms;
    if (chunk.ok != null) target.ok = chunk.ok;
    if (chunk.operation_id) target.operationId = chunk.operation_id;
    pushUniqueSummary(target.summaries, chunk.summary);
    if (chunk.kind === "tool_result") target.completed = true;
    return;
  }
  if (chunk.kind === "handoff_started") {
    acc.handoffStarted = true;
    acc.steps.push(chunk);
  } else if (chunk.kind === "truncated") {
    acc.truncated = true;
  }
}

export function createAccumulator(initialChunks?: readonly AgentRunStreamChunk[]): StreamAccumulator {
  const acc: StreamAccumulator = {
    chunks: [],
    seenSeqs: new Set<number>(),
    maxSeq: 0,
    thinkingText: "",
    outputText: "",
    pendingThinkingSep: null,
    pendingOutputSep: null,
    latestRequest: null,
    steps: [],
    segments: [],
    toolSegmentIndex: new Map<string, number>(),
    truncated: false,
    handoffStarted: false,
    tokens: { inputTokens: 0, outputTokens: 0, cachedInputTokens: 0, requestCount: 0 },
  };
  if (initialChunks) {
    for (const chunk of initialChunks) appendChunk(acc, chunk);
  }
  return acc;
}

export function appendChunk(acc: StreamAccumulator, chunk: AgentRunStreamChunk): boolean {
  if (acc.seenSeqs.has(chunk.seq)) return false;
  acc.seenSeqs.add(chunk.seq);
  acc.chunks.push(chunk);
  if (chunk.seq > acc.maxSeq) {
    acc.maxSeq = chunk.seq;
    applyChunk(acc, chunk);
  } else {
    acc.chunks.sort((a, b) => a.seq - b.seq);
    acc.maxSeq = acc.chunks[acc.chunks.length - 1]?.seq ?? 0;
    resetReducedFields(acc);
    for (const item of acc.chunks) applyChunk(acc, item);
  }
  return true;
}

export function snapshotLive(acc: StreamAccumulator): LiveSnapshot {
  return {
    thinkingText: acc.thinkingText,
    outputText: acc.outputText,
    latestRequest: acc.latestRequest,
    steps: acc.steps.slice(),
    truncated: acc.truncated,
    handoffStarted: acc.handoffStarted,
    segments: acc.segments.map(seg =>
      seg.kind === "tool" ? { ...seg, summaries: seg.summaries.slice() } : { ...seg },
    ),
    chunkCount: acc.chunks.length,
    tokens: { ...acc.tokens },
  };
}

export function reduceAgentStreamChunks(chunks: readonly AgentRunStreamChunk[]): ReducedAgentStream {
  const acc = createAccumulator();
  for (const chunk of chunks) applyChunk(acc, chunk);
  return {
    thinkingText: acc.thinkingText,
    outputText: acc.outputText,
    latestRequest: acc.latestRequest,
    steps: acc.steps.slice(),
    truncated: acc.truncated,
    handoffStarted: acc.handoffStarted,
  };
}

function buildPersistedToolGroups(timeline: AgentRunDetail["tool_timeline"]): PersistedToolInfo[] {
  const map = new Map<string, PersistedToolInfo>();
  for (const ev of timeline) {
    let group = map.get(ev.tool_call_id);
    if (!group) {
      group = {
        toolCallId: ev.tool_call_id,
        toolName: ev.tool_name,
        argumentsSummary: null,
        outputSummary: null,
        durationMs: null,
        ok: null,
        operationId: null,
        summaries: [],
        eventKinds: [],
        completed: false,
      };
      map.set(ev.tool_call_id, group);
    }
    group.eventKinds.push(ev.kind);
    if (ev.arguments_summary) group.argumentsSummary = ev.arguments_summary;
    if (ev.output_summary) group.outputSummary = ev.output_summary;
    if (ev.duration_ms != null) group.durationMs = ev.duration_ms;
    if (ev.ok != null) group.ok = ev.ok;
    if (ev.operation_id) group.operationId = ev.operation_id;
    pushUniqueSummary(group.summaries, ev.summary);
    if (ev.kind === "return") group.completed = true;
  }
  return [...map.values()];
}

export function mergeLiveAndPersistedSegments(
  liveSegments: readonly FeedSegment[],
  runDetail?: AgentRunDetail | null,
): FeedSegment[] {
  const persistedGroups = runDetail ? buildPersistedToolGroups(runDetail.tool_timeline) : [];
  const persistedById = new Map(persistedGroups.map(g => [g.toolCallId, g]));
  const seenToolCallIds = new Set<string>();

  const out: FeedSegment[] = liveSegments.map(seg => {
    if (seg.kind !== "tool") return seg;
    if (seg.toolCallId) seenToolCallIds.add(seg.toolCallId);
    const persisted = seg.toolCallId ? persistedById.get(seg.toolCallId) : undefined;
    if (!persisted) return seg;
    const summaries = seg.summaries.slice();
    for (const s of persisted.summaries) pushUniqueSummary(summaries, s);
    return {
      ...seg,
      toolName: seg.toolName || persisted.toolName,
      argumentsSummary: seg.argumentsSummary ?? persisted.argumentsSummary,
      outputSummary: seg.outputSummary ?? persisted.outputSummary,
      durationMs: seg.durationMs ?? persisted.durationMs,
      ok: seg.ok ?? persisted.ok,
      operationId: seg.operationId ?? persisted.operationId,
      summaries,
      completed: seg.completed || persisted.completed,
    };
  });

  for (const group of persistedGroups) {
    if (seenToolCallIds.has(group.toolCallId)) continue;
    out.push({
      kind: "tool",
      key: `persisted:${group.toolCallId}`,
      seq: Number.MAX_SAFE_INTEGER,
      toolCallId: group.toolCallId,
      toolName: group.toolName,
      toolStatus: group.completed
        ? "returned"
        : group.eventKinds.includes("retry")
          ? "retry"
          : TOOL_EVENT_LABELS[group.eventKinds[group.eventKinds.length - 1] ?? "call"],
      argumentsSummary: group.argumentsSummary,
      outputSummary: group.outputSummary,
      durationMs: group.durationMs,
      ok: group.ok,
      operationId: group.operationId,
      summaries: group.summaries,
      completed: group.completed,
    });
  }
  return out;
}
