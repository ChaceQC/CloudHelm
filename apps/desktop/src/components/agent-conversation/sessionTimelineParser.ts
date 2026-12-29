import type { ConvCacheTailResult } from "../../hub/convCache";
import type {
  AgentSessionState,
  AgentSessionTimelinePage,
  AgentSessionTurnItem,
  ToolDisplayKind,
} from "../../types";
import type {
  ConversationFeedItem,
  SessionThreadState,
  SubagentConflictItem,
  SubagentEventFeedItem,
  ToolCallFeedItem,
  ToolCallStatus,
} from "./sessionThreadTypes";

const VALID_DISPLAY_KINDS = new Set<ToolDisplayKind>(["diff", "terminal", "code", "search", "subagent", "json"]);
const VALID_TOOL_STATUSES = new Set<ToolCallStatus>(["streaming", "executing", "returned", "retry", "deferred"]);

export function asString(value: unknown): string | null {
  return typeof value === "string" && value.length > 0 ? value : null;
}

export function asNumber(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function asDisplayKind(value: unknown): ToolDisplayKind {
  return typeof value === "string" && VALID_DISPLAY_KINDS.has(value as ToolDisplayKind)
    ? (value as ToolDisplayKind)
    : "json";
}

export function asToolStatus(value: unknown, fallback: ToolCallStatus): ToolCallStatus {
  return typeof value === "string" && VALID_TOOL_STATUSES.has(value as ToolCallStatus)
    ? (value as ToolCallStatus)
    : fallback;
}

/** 构造 thinking / assistant_text 的跨流帧与时间线稳定步骤键；缺字段时回退 null。 */
export function makeStepKey(
  runId: string | null | undefined,
  requestSequence: number | null | undefined,
  kind: "thinking" | "assistant_text",
  partIndex?: number | null,
): string | null {
  if (!runId || typeof requestSequence !== "number" || !Number.isFinite(requestSequence)) {
    return null;
  }
  const part = typeof partIndex === "number" && Number.isFinite(partIndex) && partIndex >= 0
    ? Math.trunc(partIndex)
    : 0;
  return `step:${runId}:${Math.trunc(requestSequence)}:${kind}:${part}`;
}

function asStringList(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string" && item.trim().length > 0);
}

function asConflicts(value: unknown): SubagentConflictItem[] {
  if (!Array.isArray(value)) return [];
  const out: SubagentConflictItem[] = [];
  for (const raw of value) {
    if (typeof raw === "string" && raw.trim()) {
      out.push({ path: raw.trim() });
    } else if (raw && typeof raw === "object" && !Array.isArray(raw)) {
      const rec = raw as Record<string, unknown>;
      const path = asString(rec.path);
      if (path) out.push({ path, excerpt: asString(rec.excerpt) ?? undefined });
    }
  }
  return out;
}

function normalizeSenderKind(value: unknown): "human" | "agent" | "system" {
  if (value === "agent" || value === "system") return value;
  return "human";
}

export function finalizeStreamingDrafts(
  items: ConversationFeedItem[],
  opts?: { onlyKind?: "thinking" | "assistant_text" },
): ConversationFeedItem[] {
  let changed = false;
  const next = items.map(item => {
    if ((item.kind !== "thinking" && item.kind !== "assistant_text") || !item.streaming) return item;
    if (opts?.onlyKind && item.kind !== opts.onlyKind) return item;
    changed = true;
    return { ...item, streaming: false };
  });
  return changed ? next : items;
}

export function findMatchingUserMessageIndex(
  items: readonly ConversationFeedItem[],
  kind: "user_message" | "steer_message",
  inputId: string | null,
  runId: string | null,
  text: string,
): number {
  if (inputId) {
    const byId = items.findIndex(
      item => (item.kind === "user_message" || item.kind === "steer_message") && item.inputId === inputId,
    );
    if (byId >= 0) return byId;
  }
  const normalized = text.trim();
  return items.findIndex(
    item => item.kind === kind && item.runId === runId && item.text.trim() === normalized,
  );
}

export function mergeSubagentItem(
  existing: SubagentEventFeedItem,
  incoming: SubagentEventFeedItem,
): SubagentEventFeedItem {
  return {
    ...existing,
    source: incoming.source === "timeline" ? "timeline" : existing.source,
    turnSeq: incoming.turnSeq ?? existing.turnSeq,
    seq: incoming.seq ?? existing.seq,
    toolCallId: incoming.toolCallId ?? existing.toolCallId,
    event: incoming.event || existing.event,
    title: incoming.title ?? existing.title,
    accessMode: incoming.accessMode ?? existing.accessMode,
    state: incoming.state ?? existing.state,
    branch: incoming.branch ?? existing.branch,
    summary: incoming.summary ?? existing.summary,
    changedFiles: Array.from(new Set([...existing.changedFiles, ...incoming.changedFiles])),
    integratedCommit: incoming.integratedCommit ?? existing.integratedCommit,
    conflicts: incoming.conflicts.length > 0 ? incoming.conflicts : existing.conflicts,
    reason: incoming.reason ?? existing.reason,
    createdAt: incoming.createdAt || existing.createdAt,
    truncated: existing.truncated || incoming.truncated,
  };
}

function backfillOlderSubagent(
  newer: SubagentEventFeedItem,
  older: SubagentEventFeedItem,
): SubagentEventFeedItem {
  const branch = newer.branch ?? older.branch;
  const title = newer.title ?? older.title;
  const accessMode = newer.accessMode ?? older.accessMode;
  const toolCallId = newer.toolCallId ?? older.toolCallId;
  if (
    branch === newer.branch
    && title === newer.title
    && accessMode === newer.accessMode
    && toolCallId === newer.toolCallId
  ) {
    return newer;
  }
  return { ...newer, branch, title, accessMode, toolCallId };
}

function mergeToolItems(prev: ToolCallFeedItem, nextItem: ToolCallFeedItem): ToolCallFeedItem {
  return {
    ...prev,
    ...nextItem,
    argumentsSummary: nextItem.argumentsSummary ?? prev.argumentsSummary,
    outputSummary: nextItem.outputSummary ?? prev.outputSummary,
    summary: nextItem.summary ?? prev.summary,
    operationId: nextItem.operationId ?? prev.operationId,
    durationMs: nextItem.durationMs ?? prev.durationMs,
    ok: nextItem.ok ?? prev.ok,
    hasFullIo: nextItem.hasFullIo || prev.hasFullIo,
  };
}

export function turnToFeedItem(turn: AgentSessionTurnItem): ConversationFeedItem {
  const payload = (turn.payload ?? {}) as Record<string, unknown>;
  const truncated = payload.truncated === true;
  const fallbackKey = `turn:${turn.turn_seq}`;
  const base = {
    key: fallbackKey,
    source: "timeline" as const,
    turnSeq: turn.turn_seq,
    runId: turn.run_id,
    createdAt: turn.created_at,
    truncated,
  };

  if (turn.kind === "user_message") {
    return {
      ...base,
      kind: "user_message",
      inputId: turn.input_id,
      text: asString(payload.text) ?? "",
      senderKind: normalizeSenderKind(payload.sender_kind),
      mode: payload.mode === "steer" || payload.mode === "queue" ? payload.mode : null,
      title: asString(payload.title),
    };
  }
  if (turn.kind === "steer_message") {
    return {
      ...base,
      kind: "steer_message",
      inputId: turn.input_id,
      text: asString(payload.text) ?? "",
      senderKind: normalizeSenderKind(payload.sender_kind),
      interruptStreaming: Boolean(payload.interrupt_streaming),
    };
  }
  if (turn.kind === "thinking" || turn.kind === "assistant_text") {
    const requestSequence = asNumber(payload.request_sequence);
    const partIndex = asNumber(payload.part_index);
    const stepKey = makeStepKey(turn.run_id, requestSequence, turn.kind, partIndex);
    return {
      ...base,
      key: stepKey ?? fallbackKey,
      kind: turn.kind,
      requestSequence,
      partIndex,
      text: asString(payload.text) ?? "",
      streaming: false,
    };
  }
  if (turn.kind === "tool_call") {
    const toolCallId = turn.tool_call_id ?? asString(payload.tool_call_id) ?? `turn-tool-${turn.turn_seq}`;
    return {
      ...base,
      kind: "tool_call",
      key: `tool:${toolCallId}`,
      toolCallId,
      toolName: asString(payload.tool_name) ?? asString(payload.action) ?? "tool",
      action: asString(payload.action),
      displayKind: asDisplayKind(payload.display_kind),
      toolStatus: asToolStatus(payload.tool_status, "returned"),
      operationId: asString(payload.operation_id),
      summary: asString(payload.summary),
      argumentsSummary: asString(payload.arguments_summary),
      outputSummary: asString(payload.output_summary),
      hasFullIo: Boolean(payload.has_full_io),
      durationMs: asNumber(payload.duration_ms),
      ok: typeof payload.ok === "boolean" ? payload.ok : null,
    };
  }
  if (turn.kind === "subagent_event") {
    const childSessionId = turn.child_session_id ?? asString(payload.child_session_id) ?? "";
    const accessMode = payload.access_mode === "write_isolated" || payload.access_mode === "read_only"
      ? payload.access_mode
      : null;
    return {
      ...base,
      kind: "subagent_event",
      key: childSessionId ? `subagent:${childSessionId}` : fallbackKey,
      toolCallId: turn.tool_call_id,
      childSessionId,
      event: asString(payload.event) ?? "updated",
      title: asString(payload.title),
      accessMode,
      state: asString(payload.state) as AgentSessionState | null,
      branch: asString(payload.branch),
      summary: asString(payload.summary),
      changedFiles: asStringList(payload.changed_files),
      integratedCommit: asString(payload.integrated_commit),
      conflicts: asConflicts(payload.conflicts),
      reason: asString(payload.reason),
    };
  }
  if (turn.kind === "status_card") {
    return {
      ...base,
      kind: "status_card",
      title: asString(payload.title) ?? "状态更新",
      summary: asString(payload.summary) ?? asString(payload.text) ?? "",
      state: asString(payload.state),
      code: asString(payload.code),
      nextAction: asString(payload.next_action),
    };
  }
  return {
    ...base,
    kind: "system_notice",
    text: asString(payload.text) ?? asString(payload.message) ?? asString(payload.summary) ?? "",
    code: asString(payload.code),
    detail: asString(payload.detail),
  };
}

function appendTurnIntoList(items: ConversationFeedItem[], nextItem: ConversationFeedItem): void {
  if (nextItem.kind === "user_message" || nextItem.kind === "steer_message") {
    const idx = findMatchingUserMessageIndex(items, nextItem.kind, nextItem.inputId, nextItem.runId, nextItem.text);
    if (idx >= 0) items[idx] = nextItem;
    else items.push(nextItem);
    return;
  }
  if (nextItem.kind === "tool_call") {
    const idx = items.findIndex(item => item.kind === "tool_call" && item.toolCallId === nextItem.toolCallId);
    if (idx >= 0) items[idx] = mergeToolItems(items[idx] as ToolCallFeedItem, nextItem);
    else items.push(nextItem);
    return;
  }
  if (nextItem.kind === "thinking" || nextItem.kind === "assistant_text") {
    if (nextItem.key.startsWith("step:")) {
      const exactIdx = items.findIndex(item => item.key === nextItem.key);
      if (exactIdx >= 0) {
        items[exactIdx] = nextItem;
        return;
      }
    }
    const trimmed = nextItem.text.trim();
    let draftIdx = items.findIndex(
      item => item.source === "stream" && item.kind === nextItem.kind && item.runId === nextItem.runId && item.text.trim() === trimmed,
    );
    if (draftIdx < 0) {
      draftIdx = items.findIndex(
        item => item.source === "stream" && item.kind === nextItem.kind && item.runId === nextItem.runId,
      );
    }
    if (draftIdx >= 0) {
      items[draftIdx] = nextItem;
      return;
    }
    const dupIdx = items.findIndex(item => item.key === nextItem.key);
    if (dupIdx >= 0) items[dupIdx] = nextItem;
    else items.push(nextItem);
    return;
  }
  if (nextItem.kind === "subagent_event" && nextItem.childSessionId) {
    const idx = items.findIndex(
      item => item.kind === "subagent_event" && item.childSessionId === nextItem.childSessionId,
    );
    if (idx >= 0) items[idx] = mergeSubagentItem(items[idx] as SubagentEventFeedItem, nextItem);
    else items.push(nextItem);
    return;
  }
  if (!items.some(item => item.key === nextItem.key)) {
    items.push(nextItem);
  }
}

export interface ApplyTimelineOptions {
  /** 尾部首屏加载或 reset 重载时设为 true，直接替换当前窗口并同步 hasOlder / earliestTurnSeq / stream_cursor。 */
  replaceWindow?: boolean;
}

export function applyTimelineItems(
  state: SessionThreadState,
  page: AgentSessionTimelinePage,
  options?: ApplyTimelineOptions,
): SessionThreadState {
  if (state.sessionId && page.session_id && state.sessionId !== page.session_id) return state;

  const replaceWindow = options?.replaceWindow === true;
  const items = replaceWindow ? [] : state.items.slice();
  const timelineRunSet = new Set(replaceWindow ? [] : state.timelineRunIds);
  let lastTurnSeq = replaceWindow ? 0 : state.lastTurnSeq;
  let earliestTurnSeq = replaceWindow ? null : state.earliestTurnSeq;

  const pageStreamCursor =
    typeof page.stream_cursor === "number" && Number.isFinite(page.stream_cursor) && page.stream_cursor >= 0
      ? Math.trunc(page.stream_cursor)
      : 0;

  for (const turn of page.items) {
    if (!replaceWindow && turn.turn_seq <= state.lastTurnSeq) continue;
    lastTurnSeq = Math.max(lastTurnSeq, turn.turn_seq);
    earliestTurnSeq = earliestTurnSeq === null ? turn.turn_seq : Math.min(earliestTurnSeq, turn.turn_seq);
    if (turn.run_id) timelineRunSet.add(turn.run_id);
    appendTurnIntoList(items, turnToFeedItem(turn));
  }

  const nextCursor = replaceWindow ? pageStreamCursor : Math.max(state.cursor, pageStreamCursor);
  const nextLastAppliedSeq = replaceWindow ? pageStreamCursor : Math.max(state.lastAppliedSeq, pageStreamCursor);
  const nextHasOlder = replaceWindow ? Boolean(page.has_older) : state.hasOlder;

  return {
    ...state,
    sessionId: state.sessionId || page.session_id,
    cursor: nextCursor,
    lastAppliedSeq: nextLastAppliedSeq,
    earliestTurnSeq,
    lastTurnSeq,
    hasOlder: nextHasOlder,
    items,
    pendingInputs: page.pending_inputs,
    timelineRunIds: Array.from(timelineRunSet),
  };
}

export function hydrateStateFromCachedTail(
  baseState: SessionThreadState,
  cached: ConvCacheTailResult,
): SessionThreadState {
  const items: ConversationFeedItem[] = [];
  const timelineRunSet = new Set<string>();
  let earliestTurnSeq: number | null = cached.earliest_turn_seq;
  let lastTurnSeq = cached.latest_turn_seq ?? 0;

  const sorted = cached.items.slice().sort((a, b) => a.turn_seq - b.turn_seq);
  for (const turn of sorted) {
    earliestTurnSeq = earliestTurnSeq === null ? turn.turn_seq : Math.min(earliestTurnSeq, turn.turn_seq);
    lastTurnSeq = Math.max(lastTurnSeq, turn.turn_seq);
    if (turn.run_id) timelineRunSet.add(turn.run_id);
    appendTurnIntoList(items, turnToFeedItem(turn));
  }

  const cursor = Math.max(0, Math.trunc(cached.last_stream_cursor || 0));
  return {
    ...baseState,
    cursor,
    lastAppliedSeq: cursor,
    earliestTurnSeq,
    lastTurnSeq,
    hasOlder: cached.has_older_cached || !cached.reached_start,
    items,
    timelineRunIds: Array.from(timelineRunSet),
  };
}

export interface PrependTimelineMeta {
  hasOlder: boolean;
  earliestTurnSeq?: number | null;
}

/** 向上滚动加载更早历史页时前置插入旧记录，去重且不覆盖尾部状态、待发队列与流游标。 */
export function prependTimelineItems(
  state: SessionThreadState,
  olderTurns: readonly AgentSessionTurnItem[],
  meta: PrependTimelineMeta,
): SessionThreadState {
  const upperBound = state.earliestTurnSeq ?? Number.POSITIVE_INFINITY;
  const filtered = olderTurns
    .filter(turn => turn.turn_seq < upperBound)
    .sort((a, b) => a.turn_seq - b.turn_seq);

  const batchItems: ConversationFeedItem[] = [];
  const timelineRunSet = new Set(state.timelineRunIds);
  let nextEarliest = state.earliestTurnSeq;

  for (const turn of filtered) {
    if (turn.run_id) timelineRunSet.add(turn.run_id);
    nextEarliest = nextEarliest === null ? turn.turn_seq : Math.min(nextEarliest, turn.turn_seq);
    appendTurnIntoList(batchItems, turnToFeedItem(turn));
  }

  if (typeof meta.earliestTurnSeq === "number" && Number.isFinite(meta.earliestTurnSeq) && meta.earliestTurnSeq > 0) {
    nextEarliest = nextEarliest === null ? meta.earliestTurnSeq : Math.min(nextEarliest, meta.earliestTurnSeq);
  }

  const existingItems = state.items.slice();
  const existingKeys = new Set(existingItems.map(item => item.key));
  const existingToolIdxById = new Map<string, number>();
  const existingSubagentIdxByChildId = new Map<string, number>();

  existingItems.forEach((item, idx) => {
    if (item.kind === "tool_call") existingToolIdxById.set(item.toolCallId, idx);
    else if (item.kind === "subagent_event" && item.childSessionId) {
      existingSubagentIdxByChildId.set(item.childSessionId, idx);
    }
  });

  const prepended: ConversationFeedItem[] = [];
  let mutatedExisting = false;

  for (const candidate of batchItems) {
    if (candidate.kind === "subagent_event" && candidate.childSessionId) {
      const idx = existingSubagentIdxByChildId.get(candidate.childSessionId);
      if (idx !== undefined) {
        const current = existingItems[idx] as SubagentEventFeedItem;
        const filled = backfillOlderSubagent(current, candidate);
        if (filled !== current) {
          existingItems[idx] = filled;
          mutatedExisting = true;
        }
        continue;
      }
    }
    if (candidate.kind === "tool_call") {
      const idx = existingToolIdxById.get(candidate.toolCallId);
      if (idx !== undefined) {
        const current = existingItems[idx] as ToolCallFeedItem;
        if (!current.argumentsSummary && candidate.argumentsSummary) {
          existingItems[idx] = { ...current, argumentsSummary: candidate.argumentsSummary };
          mutatedExisting = true;
        }
        continue;
      }
    }
    if (existingKeys.has(candidate.key)) continue;
    existingKeys.add(candidate.key);
    prepended.push(candidate);
  }

  const nextHasOlder = meta.hasOlder && (nextEarliest === null || nextEarliest > 1);
  if (
    prepended.length === 0
    && !mutatedExisting
    && nextEarliest === state.earliestTurnSeq
    && nextHasOlder === state.hasOlder
    && timelineRunSet.size === state.timelineRunIds.length
  ) {
    return state;
  }

  return {
    ...state,
    earliestTurnSeq: nextEarliest,
    hasOlder: nextHasOlder,
    prependSeq: prepended.length > 0 ? state.prependSeq + 1 : state.prependSeq,
    items: prepended.length > 0 ? [...prepended, ...existingItems] : existingItems,
    timelineRunIds: Array.from(timelineRunSet),
  };
}
