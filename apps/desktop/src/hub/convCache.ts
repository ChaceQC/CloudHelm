import { invoke, isTauri } from "@tauri-apps/api/core";
import type { AgentSessionTurnItem, AgentToolIoView } from "../types";

export interface ConvCacheTailResult {
  items: AgentSessionTurnItem[];
  earliest_turn_seq: number | null;
  latest_turn_seq: number | null;
  has_older_cached: boolean;
  reached_start: boolean;
  last_stream_cursor: number;
}

export interface ConvCacheBeforeResult {
  hit_complete: boolean;
  items: AgentSessionTurnItem[];
  earliest_turn_seq: number | null;
  has_older_cached: boolean;
  reached_start: boolean;
}

export interface PutConvCacheTurnsParams {
  projectId: string;
  taskId: string;
  sessionId: string;
  items: readonly AgentSessionTurnItem[];
  rangeStart: number | null;
  rangeEnd: number | null;
  reachedStart: boolean;
  streamCursor: number | null;
}

const EMPTY_TAIL_RESULT: ConvCacheTailResult = {
  items: [],
  earliest_turn_seq: null,
  latest_turn_seq: null,
  has_older_cached: false,
  reached_start: false,
  last_stream_cursor: 0,
};

const EMPTY_BEFORE_RESULT: ConvCacheBeforeResult = {
  hit_complete: false,
  items: [],
  earliest_turn_seq: null,
  has_older_cached: false,
  reached_start: false,
};

function nativeCacheAvailable(): boolean {
  try {
    return typeof isTauri === "function" && isTauri();
  } catch {
    return false;
  }
}

function asOptionalSeq(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? Math.trunc(value) : null;
}

function asNonNegInt(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? Math.trunc(value) : 0;
}

function isValidTurnItem(raw: unknown): raw is AgentSessionTurnItem {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return false;
  const rec = raw as Record<string, unknown>;
  return typeof rec.turn_seq === "number" && Number.isFinite(rec.turn_seq) && rec.turn_seq > 0 && typeof rec.kind === "string";
}

function isValidToolIoView(raw: unknown): raw is AgentToolIoView {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return false;
  const rec = raw as Record<string, unknown>;
  return typeof rec.tool_call_id === "string" && rec.tool_call_id.length > 0 && typeof rec.tool_name === "string";
}

export async function readConvCacheTail(
  projectId: string,
  taskId: string,
  sessionId: string,
  limit: number,
): Promise<ConvCacheTailResult> {
  if (!nativeCacheAvailable() || !projectId || !taskId || !sessionId || limit <= 0) {
    return { ...EMPTY_TAIL_RESULT, items: [] };
  }
  try {
    const raw = await invoke<unknown>("hub_conv_cache_read_tail", {
      projectId,
      taskId,
      sessionId,
      limit,
    });
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      return { ...EMPTY_TAIL_RESULT, items: [] };
    }
    const rec = raw as Record<string, unknown>;
    if (!Array.isArray(rec.items)) {
      return { ...EMPTY_TAIL_RESULT, items: [] };
    }
    const items = rec.items.filter(isValidTurnItem);
    return {
      items,
      earliest_turn_seq: asOptionalSeq(rec.earliest_turn_seq) ?? (items[0]?.turn_seq ?? null),
      latest_turn_seq: asOptionalSeq(rec.latest_turn_seq) ?? (items[items.length - 1]?.turn_seq ?? null),
      has_older_cached: rec.has_older_cached === true,
      reached_start: rec.reached_start === true,
      last_stream_cursor: asNonNegInt(rec.last_stream_cursor),
    };
  } catch {
    return { ...EMPTY_TAIL_RESULT, items: [] };
  }
}

export async function readConvCacheBefore(
  projectId: string,
  taskId: string,
  sessionId: string,
  beforeTurnSeq: number,
  limit: number,
): Promise<ConvCacheBeforeResult> {
  if (!nativeCacheAvailable() || !projectId || !taskId || !sessionId || beforeTurnSeq <= 0 || limit <= 0) {
    return { ...EMPTY_BEFORE_RESULT, items: [] };
  }
  try {
    const raw = await invoke<unknown>("hub_conv_cache_read_before", {
      projectId,
      taskId,
      sessionId,
      beforeTurnSeq,
      limit,
    });
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
      return { ...EMPTY_BEFORE_RESULT, items: [] };
    }
    const rec = raw as Record<string, unknown>;
    if (typeof rec.hit_complete !== "boolean" || !Array.isArray(rec.items)) {
      return { ...EMPTY_BEFORE_RESULT, items: [] };
    }
    const items = rec.items.filter(isValidTurnItem);
    return {
      hit_complete: rec.hit_complete,
      items,
      earliest_turn_seq: asOptionalSeq(rec.earliest_turn_seq) ?? (items[0]?.turn_seq ?? null),
      has_older_cached: rec.has_older_cached === true,
      reached_start: rec.reached_start === true,
    };
  } catch {
    return { ...EMPTY_BEFORE_RESULT, items: [] };
  }
}

export async function putConvCacheTurns(params: PutConvCacheTurnsParams): Promise<void> {
  if (!nativeCacheAvailable() || !params.projectId || !params.taskId || !params.sessionId) return;
  try {
    await invoke("hub_conv_cache_put_turns", {
      projectId: params.projectId,
      taskId: params.taskId,
      sessionId: params.sessionId,
      items: params.items,
      rangeStart: params.rangeStart,
      rangeEnd: params.rangeEnd,
      reachedStart: params.reachedStart,
      streamCursor: params.streamCursor,
    });
  } catch {
    // 静默降级，不阻塞正常对话渲染
  }
}

export async function readConvCacheToolIo(
  projectId: string,
  taskId: string,
  sessionId: string,
  toolCallId: string,
): Promise<AgentToolIoView | null> {
  if (!nativeCacheAvailable() || !projectId || !taskId || !sessionId || !toolCallId) return null;
  try {
    const raw = await invoke<unknown>("hub_conv_cache_read_tool_io", {
      projectId,
      taskId,
      sessionId,
      toolCallId,
    });
    return isValidToolIoView(raw) ? raw : null;
  } catch {
    return null;
  }
}

export async function putConvCacheToolIo(
  projectId: string,
  taskId: string,
  sessionId: string,
  toolCallId: string,
  payload: AgentToolIoView,
): Promise<void> {
  if (!nativeCacheAvailable() || !projectId || !taskId || !sessionId || !toolCallId) return;
  try {
    await invoke("hub_conv_cache_put_tool_io", {
      projectId,
      taskId,
      sessionId,
      toolCallId,
      payload,
    });
  } catch {
    // 静默降级，不阻塞工具卡片展示
  }
}

export async function purgeProjectConvCache(projectId: string): Promise<void> {
  if (!nativeCacheAvailable() || !projectId) return;
  try {
    await invoke("hub_conv_cache_purge_project", { projectId });
  } catch {
    // 静默降级
  }
}

export async function purgeTaskConvCache(taskId: string): Promise<void> {
  if (!nativeCacheAvailable() || !taskId) return;
  try {
    await invoke("hub_conv_cache_purge_task", { taskId });
  } catch {
    // 静默降级
  }
}

export async function purgeSessionConvCache(sessionId: string): Promise<void> {
  if (!nativeCacheAvailable() || !sessionId) return;
  try {
    await invoke("hub_conv_cache_purge_session", { sessionId });
  } catch {
    // 静默降级
  }
}
