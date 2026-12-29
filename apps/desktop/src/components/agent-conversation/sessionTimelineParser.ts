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

function turnToFeedItem(turn: AgentSessionTurnItem): ConversationFeedItem {
  const payload = (turn.payload ?? {}) as Record<string, unknown>;
  const truncated = payload.truncated === true;
  const key = `turn:${turn.turn_seq}`;
  const base = { key, source: "timeline" as const, turnSeq: turn.turn_seq, runId: turn.run_id, createdAt: turn.created_at, truncated };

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
    return { ...base, kind: turn.kind, text: asString(payload.text) ?? "", streaming: false };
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
      key: childSessionId ? `subagent:${childSessionId}` : key,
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

export function applyTimelineItems(
  state: SessionThreadState,
  page: AgentSessionTimelinePage,
): SessionThreadState {
  if (state.sessionId && page.session_id && state.sessionId !== page.session_id) return state;

  const items = state.items.slice();
  const timelineRunSet = new Set(state.timelineRunIds);
  let lastTurnSeq = state.lastTurnSeq;

  for (const turn of page.items) {
    if (turn.turn_seq <= state.lastTurnSeq) continue;
    lastTurnSeq = Math.max(lastTurnSeq, turn.turn_seq);
    if (turn.run_id) timelineRunSet.add(turn.run_id);

    const nextItem = turnToFeedItem(turn);
    if (nextItem.kind === "user_message" || nextItem.kind === "steer_message") {
      const idx = findMatchingUserMessageIndex(items, nextItem.kind, nextItem.inputId, nextItem.runId, nextItem.text);
      if (idx >= 0) items[idx] = nextItem;
      else items.push(nextItem);
      continue;
    }
    if (nextItem.kind === "tool_call") {
      const idx = items.findIndex(item => item.kind === "tool_call" && item.toolCallId === nextItem.toolCallId);
      if (idx >= 0) {
        const prev = items[idx] as ToolCallFeedItem;
        items[idx] = {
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
      } else {
        items.push(nextItem);
      }
      continue;
    }
    if (nextItem.kind === "thinking" || nextItem.kind === "assistant_text") {
      const trimmed = nextItem.text.trim();
      let draftIdx = items.findIndex(
        item => item.source === "stream" && item.kind === nextItem.kind && item.runId === nextItem.runId && item.text.trim() === trimmed,
      );
      if (draftIdx < 0) {
        draftIdx = items.findIndex(
          item => item.source === "stream" && item.kind === nextItem.kind && item.runId === nextItem.runId,
        );
      }
      if (draftIdx >= 0) items[draftIdx] = nextItem;
      else items.push(nextItem);
      continue;
    }
    if (nextItem.kind === "subagent_event" && nextItem.childSessionId) {
      const idx = items.findIndex(
        item => item.kind === "subagent_event" && item.childSessionId === nextItem.childSessionId,
      );
      if (idx >= 0) items[idx] = mergeSubagentItem(items[idx] as SubagentEventFeedItem, nextItem);
      else items.push(nextItem);
      continue;
    }
    if (!items.some(item => item.key === nextItem.key)) {
      items.push(nextItem);
    }
  }

  return {
    ...state,
    sessionId: state.sessionId || page.session_id,
    lastTurnSeq,
    items,
    pendingInputs: page.pending_inputs,
    timelineRunIds: Array.from(timelineRunSet),
  };
}
