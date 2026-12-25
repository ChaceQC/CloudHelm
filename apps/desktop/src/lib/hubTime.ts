import { createContext, useContext, useEffect, useReducer } from "react";

export const HubClock = createContext(Date.now);

const BASE_TICK_MS = 15_000;
type TickListener = (tickCount: number) => void;

const listeners = new Set<TickListener>();
let timerId: ReturnType<typeof setInterval> | null = null;
let globalTick = 0;

function subscribeGlobalClock(listener: TickListener): () => void {
  listeners.add(listener);
  if (timerId === null) {
    timerId = setInterval(() => {
      globalTick += 1;
      for (const fn of listeners) fn(globalTick);
    }, BASE_TICK_MS);
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && timerId !== null) {
      clearInterval(timerId);
      timerId = null;
    }
  };
}

export function useHubTime(intervalMs: number | null) {
  const now = useContext(HubClock);
  const [, tick] = useReducer(count => count + 1, 0);
  const step = intervalMs === null ? null : Math.max(1, Math.round(intervalMs / BASE_TICK_MS));

  useEffect(() => {
    if (step === null) return;
    return subscribeGlobalClock(count => {
      if (count % step === 0) tick();
    });
  }, [step]);

  // 数据更新时直接读取最新时钟值，避免等待下一次定时滴答。
  return now();
}

export function approvalExpiry(deadlineMs: number, minutes: number, nowMs: number) {
  return new Date(Math.min(deadlineMs, nowMs + minutes * 60_000)).toISOString();
}
