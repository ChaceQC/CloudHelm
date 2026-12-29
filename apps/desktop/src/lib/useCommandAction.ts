import { useCallback, useRef, useState } from "react";
import type { PendingCommand } from "../types";
import type { CommandOptions, CommandOutcome, Hub } from "../useHub";

export interface RunActionOptions extends CommandOptions {
  /** 同一个 Hook 管理多个按钮时用于区分各自 loading 状态的键。 */
  actionKey?: string;
}

export function useCommandAction(hub: Hub) {
  const [busyKeys, setBusyKeys] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [pendingConflict, setPendingConflict] = useState<PendingCommand | null>(null);
  const hubRef = useRef(hub);
  hubRef.current = hub;

  const clearError = useCallback(() => {
    setError("");
    setPendingConflict(null);
  }, []);

  const enterKey = useCallback((key: string) => {
    setBusyKeys(prev => (prev.includes(key) ? prev : [...prev, key]));
  }, []);

  const leaveKey = useCallback((key: string) => {
    setBusyKeys(prev => prev.filter(item => item !== key));
  }, []);

  const run = useCallback(async (
    route: string,
    body: Record<string, unknown>,
    method: "POST" | "PATCH" | "DELETE" = "POST",
    options?: RunActionOptions,
  ): Promise<CommandOutcome> => {
    const key = options?.actionKey ?? options?.lockKey ?? `${method}:${route}`;
    setError("");
    setPendingConflict(null);
    enterKey(key);
    try {
      const outcome = await hubRef.current.command(route, body, method, {
        lockKey: options?.lockKey,
        suppressErrorToast: options?.suppressErrorToast ?? true,
      });
      if (!outcome.ok) {
        if (outcome.error) setError(outcome.error);
        const match = hubRef.current.pending.find(p => p.route === route && p.method === method) ?? null;
        setPendingConflict(match);
      }
      return outcome;
    } finally {
      leaveKey(key);
    }
  }, [enterKey, leaveKey]);

  const runCustom = useCallback(async <T extends CommandOutcome>(
    actionKey: string,
    fn: () => Promise<T>,
  ): Promise<T> => {
    setError("");
    setPendingConflict(null);
    enterKey(actionKey);
    try {
      const outcome = await fn();
      if (!outcome.ok && outcome.error) {
        setError(outcome.error);
      }
      return outcome;
    } finally {
      leaveKey(actionKey);
    }
  }, [enterKey, leaveKey]);

  const isRunning = useCallback((key?: string) => {
    if (!key) return busyKeys.length > 0;
    return busyKeys.includes(key);
  }, [busyKeys]);

  return {
    running: busyKeys.length > 0,
    busyKeys,
    isRunning,
    error,
    pendingConflict,
    setError,
    clearError,
    run,
    runCustom,
  };
}
