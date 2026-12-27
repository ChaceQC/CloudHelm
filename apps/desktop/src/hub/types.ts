import { invoke } from "@tauri-apps/api/core";
import type { MutableRefObject } from "react";
import type { DomainRevs } from "../lib/syncDomains";
import type {
  Batch, CommandReceipt, Json, PendingCommand, ProjectEnvironmentRef,
  ProjectInbox, ProjectOverview, SyncNotice,
} from "../types";

export type { DomainRevs };

export interface AckEntry {
  key: string;
  generation: string;
  epoch: number;
  kind: "receipt" | "rejection";
}

export interface OperationStatusSnapshot {
  operation_id: string;
  state: string;
  code?: string | null;
  summary?: string | null;
  updated_at?: string | null;
  checked_at: string;
}

export interface ReceiptEntry {
  receipt: CommandReceipt;
  route: string;
  method?: string;
  recordedAt: string;
  projectId?: string;
  operationId?: string | null;
  operationStatus?: OperationStatusSnapshot | null;
}

export interface CommandFeedback {
  receipt: CommandReceipt;
  route: string;
  method: string;
  suppressErrorToast?: boolean;
  seq: number;
}

export interface CommandOptions {
  lockKey?: string;
  suppressErrorToast?: boolean;
}

export interface CommandOutcome {
  ok: boolean;
  receipt?: CommandReceipt;
  error?: string;
}

export interface SyncScope {
  projectId: string;
  streamId: string;
  permissionRevision: number;
  consumedCursor: number;
  subscriptionId: string;
  live: boolean;
  runVersions: Map<string, number>;
}

export interface RefreshOptions {
  manual?: boolean;
  forceResubscribe?: boolean;
  silent?: boolean;
  skipInbox?: boolean;
}

export interface HubSharedRefs {
  projectRef: MutableRefObject<string>;
  revisionRef: MutableRefObject<number>;
  scopeEpochRef: MutableRefObject<number>;
  epochRef: MutableRefObject<number>;
  projectsReqSeqRef: MutableRefObject<number>;
  activeGenRef: MutableRefObject<string | null>;
  renderedGenRef: MutableRefObject<string | null>;
  inFlightRef: MutableRefObject<Set<string>>;
  hubTimeOriginRef: MutableRefObject<number | null>;
  overviewRef: MutableRefObject<ProjectOverview | null>;
  inboxRef: MutableRefObject<ProjectInbox | null>;
  pendingRef: MutableRefObject<PendingCommand[]>;
  scopeRef: MutableRefObject<SyncScope | null>;
  previewEpochRef: MutableRefObject<number>;
  lastOverviewCursorRef: MutableRefObject<number>;
  lastInboxCursorRef: MutableRefObject<number>;
}

export const EVENT_LIMIT = 100;
export const RECEIPT_HISTORY_LIMIT = 20;
export const EVENT_DEBOUNCE_MS = 220;
export const RECONNECT_DELAYS_MS = [1000, 2000, 4000, 8000, 15000];
export const EMPTY_ENVIRONMENTS: ProjectEnvironmentRef[] = [];
export const EMPTY_ACTIONS: string[] = [];
export const EMPTY_DELETED_SET: ReadonlySet<string> = new Set();

const TERMINAL_OPERATION_STATES = new Set([
  "succeeded",
  "completed",
  "failed",
  "failed_known",
  "cancelled",
  "closed",
  "closed_unstarted",
  "closed_retained",
  "ended_reconciled",
  "safely_stopped",
  "rejected",
  "invalidated",
  "expired",
  "revoked",
  "merged",
  "withdrawn",
  "conflict",
  "passed",
  "changes_requested",
  "skipped",
  "disposed",
  "deleted",
]);

export function isTerminalOperationState(state?: string | null): boolean {
  if (!state) return false;
  return TERMINAL_OPERATION_STATES.has(state);
}

export function extractOperationId(result?: Json | null): string | null {
  if (!result || typeof result !== "object") return null;
  const direct = result.operation_id;
  if (typeof direct === "string" && direct.trim()) return direct.trim();
  const task = result.task;
  if (task && typeof task === "object" && !Array.isArray(task)) {
    const nested = (task as Json).operation_id;
    if (typeof nested === "string" && nested.trim()) return nested.trim();
  }
  return null;
}

export function isBatchData(data: SyncNotice["data"]): data is Batch {
  return Boolean(data && typeof data === "object" && "events" in data && "stream_id" in data);
}

export function noticeCode(data: SyncNotice["data"]): string {
  if (data && typeof data === "object" && "code" in data && typeof data.code === "string") {
    return data.code;
  }
  return "";
}

export function safeInvoke(command: string, args?: Record<string, unknown>) {
  try {
    void invoke(command, args).catch(() => {});
  } catch {
    // 非 Tauri 或浏览器环境下忽略原生通道清理
  }
}

export function isProjectScopedRoute(route: string, projectId: string): boolean {
  if (!projectId) return false;
  const encoded = encodeURIComponent(projectId);
  return (
    route.startsWith(`/api/projects/${encoded}/`)
    || route === `/api/projects/${encoded}`
    || route.startsWith("/api/tasks/")
    || route.startsWith("/api/merge-queue/")
    || route.startsWith("/api/workspaces/")
  );
}
