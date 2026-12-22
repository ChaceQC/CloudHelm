import { createContext, useContext, useEffect, useReducer } from "react";

export const HubClock = createContext(Date.now);

export function useHubTime(intervalMs: number | null) {
  const now = useContext(HubClock);
  const [, tick] = useReducer(count => count + 1, 0);
  useEffect(() => {
    if (intervalMs === null) return;
    const timer = setInterval(tick, intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  // 数据更新时也要重新读时间，避免用上次定时刷新的时间判断新事件。
  return now();
}

export function approvalExpiry(deadlineMs: number, minutes: number, nowMs: number) {
  return new Date(Math.min(deadlineMs, nowMs + minutes * 60_000)).toISOString();
}
