import { invoke } from "@tauri-apps/api/core";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  codeOf, HubError, postRead as apiPostRead, read, request,
  sessionChanged, submitSecretWithMeta as apiSubmitSecretWithMeta,
} from "../api";
import { invalidateQueryCache } from "../lib/queryCache";
import { applyReceiptDomainEffects, type DomainRevs } from "../lib/syncDomains";
import type { CommandReceipt, Connection, HubRequest, PendingCommand, Reply } from "../types";
import { fetchReceiptOperationUpdates, hasOpenTrackedOperations } from "./receiptOperations";
import {
  extractOperationId, RECEIPT_HISTORY_LIMIT, safeInvoke,
  type AckEntry, type CommandFeedback, type CommandOptions, type CommandOutcome,
  type HubSharedRefs, type ReceiptEntry, type RefreshOptions,
} from "./types";

interface UseHubCommandsParams {
  refs: HubSharedRefs;
  connection: Connection;
  domainRevs: DomainRevs;
  availableActions: readonly string[];
  now: () => number;
  setError: (value: string) => void;
  setDomainRevs: React.Dispatch<React.SetStateAction<DomainRevs>>;
  recordDeleted: (entries: Array<{ kind: string; id: string; version: number }>) => void;
  refresh: (id?: string, generation?: string | null, options?: RefreshOptions) => Promise<void>;
  refreshInbox: (id?: string, generation?: string | null) => Promise<void>;
  rebuildProjectAfterPermissionChange: (id?: string, generation?: string | null) => Promise<void>;
  handleAuthError: (reason: unknown, route?: string) => boolean;
  onRevokeSession: () => void;
}

export function useHubCommands({
  refs, connection, domainRevs, availableActions, now, setError, setDomainRevs,
  recordDeleted, refresh, refreshInbox, rebuildProjectAfterPermissionChange,
  handleAuthError, onRevokeSession,
}: UseHubCommandsParams) {
  const [lastFeedback, setLastFeedback] = useState<CommandFeedback | null>(null);
  const [ackQueue, setAckQueue] = useState<AckEntry[]>([]);
  const [receiptHistory, setReceiptHistory] = useState<ReceiptEntry[]>([]);
  const [pending, setPending] = useState<PendingCommand[]>([]);
  const [inFlightKeys, setInFlightKeys] = useState<ReadonlySet<string>>(() => new Set());

  const feedbackSeqRef = useRef(0);
  const receiptHistoryRef = useRef<ReceiptEntry[]>([]);
  receiptHistoryRef.current = receiptHistory;
  refs.pendingRef.current = pending;

  const matches = (generation: string, expected: number) =>
    refs.activeGenRef.current === generation && refs.epochRef.current === expected;

  const clearInFlight = useCallback(() => {
    refs.inFlightRef.current.clear();
    setInFlightKeys(new Set());
  }, [refs.inFlightRef]);

  const resetFeedback = useCallback(() => {
    setLastFeedback(null);
    setAckQueue([]);
    setReceiptHistory([]);
  }, []);

  const loadPending = async (generation: string, expected: number) => {
    const original = await invoke<HubRequest[]>("hub_pending", { generation });
    if (!matches(generation, expected)) throw new HubError("session_changed");
    const commands = original.map(item => ({ ...item, generation }));
    setPending(commands);
    return commands;
  };

  useEffect(() => {
    if (ackQueue.length === 0) return;
    const batch = ackQueue;
    setAckQueue([]);
    for (const item of batch) {
      if (!matches(item.generation, item.epoch)) continue;
      void invoke("hub_ack", { generation: item.generation, key: item.key }).then(() => {
        if (matches(item.generation, item.epoch)) {
          setPending(previous => previous.filter(p => p.idempotency_key !== item.key));
        }
      }).catch(reason => {
        if (matches(item.generation, item.epoch)) {
          setError(codeOf(reason) + (item.kind === "rejection" ? " · 拒绝记录保留在本机" : " · 结果记录保留在本机"));
        }
      });
    }
  }, [ackQueue]);

  const refreshReceiptOperations = useCallback(async (options?: { force?: boolean }) => {
    const generation = refs.renderedGenRef.current;
    const expected = refs.epochRef.current;
    if (!generation || !matches(generation, expected) || !availableActions.includes("operation.query")) return;

    const updates = await fetchReceiptOperationUpdates({
      generation,
      defaultProjectId: refs.projectRef.current,
      history: receiptHistoryRef.current,
      force: options?.force,
      now,
      isCurrent: () => matches(generation, expected),
    });
    if (updates.size === 0 || !matches(generation, expected)) return;
    setReceiptHistory(prev => prev.map(entry => {
      const opId = entry.operationId ?? extractOperationId(entry.receipt.result);
      const nextStatus = opId ? updates.get(opId) : undefined;
      return nextStatus ? { ...entry, operationId: opId, operationStatus: nextStatus } : entry;
    }));
  }, [availableActions, now, refs]);

  useEffect(() => {
    if (domainRevs.operations > 0 && hasOpenTrackedOperations(receiptHistoryRef.current)) {
      void refreshReceiptOperations({ force: true });
    }
  }, [domainRevs.operations, refreshReceiptOperations]);

  const recordReceipt = (receipt: CommandReceipt, cmd: HubRequest, suppressErrorToast: boolean) => {
    const opId = extractOperationId(receipt.result);
    setLastFeedback({ receipt, route: cmd.route, method: cmd.method, suppressErrorToast, seq: ++feedbackSeqRef.current });
    setReceiptHistory(previous => [
      {
        receipt,
        route: cmd.route,
        method: cmd.method,
        recordedAt: new Date(now()).toISOString(),
        projectId: refs.projectRef.current || undefined,
        operationId: opId,
      },
      ...previous.filter(item => item.receipt.idempotency_key !== receipt.idempotency_key),
    ].slice(0, RECEIPT_HISTORY_LIMIT));
  };

  const query = async <T,>(route: string, isCurrent?: () => boolean): Promise<T> => {
    const generation = refs.renderedGenRef.current;
    const expected = refs.epochRef.current;
    const expectedScopeEpoch = refs.scopeEpochRef.current;
    if (!generation) throw new HubError("session_changed");
    const requestProject = refs.projectRef.current;
    const matchesQuery = () =>
      matches(generation, expected)
      && refs.scopeEpochRef.current === expectedScopeEpoch
      && refs.projectRef.current === requestProject
      && (!isCurrent || isCurrent());
    if (!matchesQuery()) throw new HubError("session_changed");
    try {
      const value = await read<T>(generation, route);
      if (!matchesQuery()) throw new HubError("session_changed");
      return value;
    } catch (reason) {
      if (!matchesQuery()) throw new HubError("session_changed");
      if (!sessionChanged(reason) && (handleAuthError(reason, route) || !isCurrent)) {
        if (!(reason instanceof HubError && reason.status === 403)) setError(codeOf(reason));
      }
      throw reason;
    }
  };

  const execute = async (
    cmd: HubRequest,
    retry = false,
    owner = refs.renderedGenRef.current,
    lockKey = `${cmd.method}:${cmd.route}`,
    suppressErrorToast = false,
  ): Promise<CommandOutcome> => {
    const generation = owner;
    const expected = refs.epochRef.current;
    const key = cmd.idempotency_key;
    if (!generation || !matches(generation, expected) || !key) return { ok: false, error: "session_changed" };
    if (refs.inFlightRef.current.has(lockKey)) return { ok: false, error: "当前操作正在提交，请稍候" };

    refs.inFlightRef.current.add(lockKey);
    setInFlightKeys(new Set(refs.inFlightRef.current));
    setError("");
    setPending(previous => previous.some(item => item.idempotency_key === key) ? previous : [...previous, { ...cmd, generation }]);

    try {
      const result = retry ? await invoke<Reply>("hub_retry", { generation, key }) : await request(generation, cmd);
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      try { await loadPending(generation, expected); }
      catch (reason) {
        if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
        setError(codeOf(reason) + " · 无法读取待确认操作日志");
      }
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };

      if ("rejection" in result) {
        const { rejection } = result;
        if (rejection.status === 401) { onRevokeSession(); return { ok: false, error: rejection.code }; }
        if (rejection.status === 403 && (rejection.code === "access_revoked" || rejection.code === "authorization_changed")) {
          void rebuildProjectAfterPermissionChange(refs.projectRef.current, generation);
          return { ok: false, error: rejection.code };
        }
        const synthesized: CommandReceipt = {
          command_id: "", idempotency_key: rejection.idempotency_key,
          status: rejection.status, result: rejection.result,
        };
        setAckQueue(prev => [...prev, { key: rejection.idempotency_key, generation, epoch: expected, kind: "rejection" }]);
        recordReceipt(synthesized, cmd, suppressErrorToast);
        return { ok: false, receipt: synthesized, error: rejection.code };
      }

      if (!result.receipt) {
        const code = String(result.body.code ?? "command_unconfirmed");
        if (!handleAuthError(new HubError(code, result.status), cmd.route)) setError(`${code} · 操作结果待确认`);
        return { ok: false, error: code };
      }

      const confirmed = result.receipt;
      setAckQueue(prev => [...prev, { key: confirmed.idempotency_key, generation, epoch: expected, kind: "receipt" }]);
      recordReceipt(confirmed, cmd, suppressErrorToast);

      const body = (confirmed.result.task as Record<string, unknown> | undefined) ?? confirmed.result;
      const rejected = confirmed.status >= 400;
      if (!rejected) {
        const deletedTaskMatch = /^\/api\/tasks\/([^/]+)\/delete$/.exec(cmd.route.split("?")[0]);
        if (deletedTaskMatch) {
          recordDeleted([{ kind: "task", id: decodeURIComponent(deletedTaskMatch[1]), version: Number.MAX_SAFE_INTEGER }]);
        }
        invalidateQueryCache(generation);
        setDomainRevs(prev => applyReceiptDomainEffects(prev, confirmed.affected_domains, confirmed.affected_binding_ids));
        if (refs.projectRef.current) {
          const domains = confirmed.affected_domains ?? [];
          const needOverview = domains.length === 0 || domains.includes("overview");
          const needInbox = domains.length === 0 || domains.includes("inbox");
          if (needOverview) void refresh(refs.projectRef.current, generation, { silent: true, skipInbox: !needInbox });
          else if (needInbox) void refreshInbox(refs.projectRef.current, generation);
        }
      }
      return { ok: !rejected, receipt: confirmed, error: rejected ? String(body?.code ?? `HTTP ${confirmed.status}`) : undefined };
    } catch (reason) {
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      let unresolved: boolean | undefined;
      try {
        const commands = await loadPending(generation, expected);
        unresolved = commands.some(item => item.idempotency_key === key);
      } catch {
        if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      }
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      setError(codeOf(reason) + (unresolved === undefined ? " · 无法读取待确认操作日志" : unresolved ? " · 操作结果待确认" : ""));
      return { ok: false, error: codeOf(reason) };
    } finally {
      refs.inFlightRef.current.delete(lockKey);
      if (matches(generation, expected)) setInFlightKeys(new Set(refs.inFlightRef.current));
    }
  };

  const command = (
    route: string,
    body: Record<string, unknown>,
    method: "POST" | "PATCH" | "DELETE" = "POST",
    options?: CommandOptions,
  ): Promise<CommandOutcome> => {
    const generation = refs.renderedGenRef.current;
    if (!generation || generation !== refs.activeGenRef.current) return Promise.resolve({ ok: false, error: "session_changed" });
    if (connection !== "live") return Promise.resolve({ ok: false, error: "离线只读状态，重连后恢复写入" });
    const lockKey = options?.lockKey ?? `${method}:${route}`;
    if (refs.inFlightRef.current.has(lockKey)) return Promise.resolve({ ok: false, error: "当前操作正在提交，请稍候" });
    if (refs.pendingRef.current.some(p => p.route === route && p.method === method)) {
      const msg = "该操作有上次未确认的请求，请先核对结果";
      if (!options?.suppressErrorToast) setError(msg);
      return Promise.resolve({ ok: false, error: msg });
    }
    return execute({ method, route, body, idempotency_key: crypto.randomUUID() }, false, generation, lockKey, Boolean(options?.suppressErrorToast));
  };

  const postRead = async <T,>(route: string, body: Record<string, unknown>): Promise<T> => {
    const generation = refs.renderedGenRef.current;
    const expected = refs.epochRef.current;
    if (!generation || !matches(generation, expected)) throw new HubError("session_changed");
    try {
      const value = await apiPostRead<T>(generation, route, body);
      if (!matches(generation, expected)) throw new HubError("session_changed");
      return value;
    } catch (reason) {
      if (matches(generation, expected) && !sessionChanged(reason)) handleAuthError(reason, route);
      throw reason;
    }
  };

  const submitSecret = async <T,>(route: string, body: Record<string, unknown>): Promise<T> => {
    const generation = refs.renderedGenRef.current;
    const expected = refs.epochRef.current;
    if (!generation || !matches(generation, expected)) throw new HubError("session_changed");
    if (connection !== "live") throw new HubError("需保持实时连接状态才能写入");
    try {
      const response = await apiSubmitSecretWithMeta<T>(generation, route, body);
      if (!matches(generation, expected)) throw new HubError("session_changed");
      invalidateQueryCache(generation);
      setDomainRevs(prev => applyReceiptDomainEffects(prev, response.affected_domains, response.affected_binding_ids));
      return response.body;
    } catch (reason) {
      if (matches(generation, expected) && !sessionChanged(reason)) handleAuthError(reason, route);
      throw reason;
    }
  };

  const subscribeServiceLogs = async (params: {
    projectId: string; bindingId: string; service: string; tail: number; subscriptionId: string;
  }) => {
    const generation = refs.renderedGenRef.current;
    if (!generation || generation !== refs.activeGenRef.current) throw new HubError("session_changed");
    return invoke<string>("hub_subscribe_service_logs", { generation, ...params });
  };

  const unsubscribeServiceLogs = (subscriptionId?: string) => {
    safeInvoke("hub_unsubscribe_service_logs", { subscriptionId: subscriptionId ?? null });
  };

  const isBusy = useCallback((lockKey?: string) => (lockKey ? inFlightKeys.has(lockKey) : inFlightKeys.size > 0), [inFlightKeys]);

  const retry = (original: PendingCommand): Promise<CommandOutcome> => {
    if (connection !== "live") return Promise.resolve({ ok: false, error: "离线只读状态，重连后恢复写入" });
    return execute(original, true, original.generation, `retry:${original.idempotency_key}`);
  };

  return {
    lastFeedback, receiptHistory, pending, setPending, inFlightKeys, isBusy,
    clearInFlight, resetFeedback, loadPending, refreshReceiptOperations,
    query, postRead, command, submitSecret, retry,
    subscribeServiceLogs, unsubscribeServiceLogs,
  };
}
