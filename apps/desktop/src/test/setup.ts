/**
 * 桌面端前端测试公共初始化文件。
 *
 * 1. 自动挂载 `@testing-library/jest-dom/vitest` 断言扩展与用例后 DOM 清理；
 * 2. 补齐 jsdom 缺失的浏览器 API（`window.matchMedia`、`ResizeObserver`、
 *    `IntersectionObserver`、`Element.prototype.scrollIntoView`）；
 * 3. Tauri 原生接口（`@tauri-apps/api/core`、`@tauri-apps/api/event`）模拟指引：
 *
 * 在组件或 Hook 测试文件顶部按需调用 `vi.mock` 拦截原生通道：
 *
 * ```ts
 * import { vi } from "vitest";
 *
 * const invokeMock = vi.fn();
 * const unlistenMock = vi.fn();
 * const listenMock = vi.fn(async () => unlistenMock);
 *
 * vi.mock("@tauri-apps/api/core", () => ({
 *   invoke: (...args: unknown[]) => invokeMock(...args),
 * }));
 *
 * vi.mock("@tauri-apps/api/event", () => ({
 *   listen: (...args: unknown[]) => listenMock(...args),
 * }));
 * ```
 *
 * 若测试需要主动向 `listen` 回调推送服务端事件，可复用下方导出的 `createTauriEventBus()`。
 */

import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(() => {
  cleanup();
});

if (typeof window !== "undefined") {
  if (typeof window.matchMedia !== "function") {
    Object.defineProperty(window, "matchMedia", {
      writable: true,
      configurable: true,
      value: (query: string): MediaQueryList => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: () => {},
        removeListener: () => {},
        addEventListener: () => {},
        removeEventListener: () => {},
        dispatchEvent: () => false,
      }),
    });
  }

  if (typeof window.ResizeObserver !== "function") {
    class MockResizeObserver implements ResizeObserver {
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
    }
    window.ResizeObserver = MockResizeObserver;
    globalThis.ResizeObserver = MockResizeObserver;
  }

  if (typeof window.IntersectionObserver !== "function") {
    class MockIntersectionObserver implements IntersectionObserver {
      readonly root = null;
      readonly rootMargin = "";
      readonly thresholds: ReadonlyArray<number> = [];
      observe(): void {}
      unobserve(): void {}
      disconnect(): void {}
      takeRecords(): IntersectionObserverEntry[] {
        return [];
      }
    }
    window.IntersectionObserver = MockIntersectionObserver;
    globalThis.IntersectionObserver = MockIntersectionObserver;
  }

  if (typeof Element !== "undefined" && typeof Element.prototype.scrollIntoView !== "function") {
    Element.prototype.scrollIntoView = () => {};
  }
}

export interface TauriEventEnvelope<T = unknown> {
  event: string;
  payload: T;
}

type TauriEventHandler<T = unknown> = (event: TauriEventEnvelope<T>) => void;

/**
 * 轻量 Tauri 事件总线测试辅助器，配合 `vi.mock("@tauri-apps/api/event", ...)` 使用，
 * 便于在单测中模拟后端 SSE 同步推送或原生窗口事件。
 */
export function createTauriEventBus() {
  const listeners = new Map<string, Set<TauriEventHandler>>();

  return {
    async listen<T = unknown>(eventName: string, handler: TauriEventHandler<T>): Promise<() => void> {
      const bucket = listeners.get(eventName) ?? new Set<TauriEventHandler>();
      const typed = handler as TauriEventHandler;
      bucket.add(typed);
      listeners.set(eventName, bucket);
      return () => {
        bucket.delete(typed);
        if (bucket.size === 0) listeners.delete(eventName);
      };
    },
    emit<T = unknown>(eventName: string, payload: T): void {
      const bucket = listeners.get(eventName);
      if (!bucket) return;
      for (const handler of [...bucket]) {
        handler({ event: eventName, payload });
      }
    },
    clear(): void {
      listeners.clear();
    },
  };
}
