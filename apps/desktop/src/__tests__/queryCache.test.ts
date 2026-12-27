import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  clearQueryCache,
  DEFAULT_QUERY_CACHE_TTL_MS,
  dedupedRead,
  getQueryCacheStats,
  invalidateQueryCache,
} from "../lib/queryCache";

function createDeferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

describe("queryCache 请求去重与短窗共享缓存", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-28T00:00:00Z"));
    clearQueryCache();
  });

  afterEach(() => {
    clearQueryCache();
    vi.useRealTimers();
  });

  it("并发请求同一 scopeKey 与 route 时合并为单次网络请求", async () => {
    const deferred = createDeferred<{ id: string; status: string }>();
    const fetcher = vi.fn(() => deferred.promise);

    const calls = Array.from({ length: 6 }, () =>
      dedupedRead("gen-1:proj-a", "/api/projects/proj-a/deployment-plans/plan-1", fetcher),
    );

    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(getQueryCacheStats().inFlightCount).toBe(1);

    deferred.resolve({ id: "plan-1", status: "succeeded" });
    const results = await Promise.all(calls);

    expect(results).toHaveLength(6);
    for (const item of results) {
      expect(item).toEqual({ id: "plan-1", status: "succeeded" });
    }
    expect(getQueryCacheStats()).toEqual({ cachedCount: 1, inFlightCount: 0 });
  });

  it("在默认短窗 TTL 内重复读取直接命中缓存，过期后重新发起请求", async () => {
    const fetcher = vi
      .fn<() => Promise<{ rev: number }>>()
      .mockResolvedValueOnce({ rev: 1 })
      .mockResolvedValueOnce({ rev: 2 });

    const first = await dedupedRead("scope-1", "/api/projects/proj-alpha/secrets", fetcher);
    expect(first).toEqual({ rev: 1 });
    expect(fetcher).toHaveBeenCalledTimes(1);

    // 仍在默认短窗内，直接命中缓存
    vi.advanceTimersByTime(DEFAULT_QUERY_CACHE_TTL_MS - 100);
    const second = await dedupedRead("scope-1", "/api/projects/proj-alpha/secrets", fetcher);
    expect(second).toEqual({ rev: 1 });
    expect(fetcher).toHaveBeenCalledTimes(1);

    // 超过 TTL 后重新请求
    vi.advanceTimersByTime(100);
    const third = await dedupedRead("scope-1", "/api/projects/proj-alpha/secrets", fetcher);
    expect(third).toEqual({ rev: 2 });
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("不同 scopeKey 之间相互隔离，不会串用缓存", async () => {
    const fetcherA = vi.fn(async () => ({ project: "A" }));
    const fetcherB = vi.fn(async () => ({ project: "B" }));

    const [resA, resB] = await Promise.all([
      dedupedRead("scope-a", "/api/projects/shared/config-files", fetcherA),
      dedupedRead("scope-b", "/api/projects/shared/config-files", fetcherB),
    ]);

    expect(resA).toEqual({ project: "A" });
    expect(resB).toEqual({ project: "B" });
    expect(fetcherA).toHaveBeenCalledTimes(1);
    expect(fetcherB).toHaveBeenCalledTimes(1);
  });

  it("支持按 scopeKey 与 routePrefix 精确失效缓存", async () => {
    const f1 = vi.fn().mockResolvedValueOnce("v1").mockResolvedValueOnce("v2");
    const f2 = vi.fn().mockResolvedValueOnce("cfg-1").mockResolvedValueOnce("cfg-2");
    const f3 = vi.fn().mockResolvedValueOnce("other-1").mockResolvedValueOnce("other-2");

    await dedupedRead("s1", "/api/projects/proj-alpha/secrets", f1);
    await dedupedRead("s1", "/api/projects/proj-alpha/config-files", f2);
    await dedupedRead("s2", "/api/projects/proj-alpha/secrets", f3);

    // 仅失效 s1 下的 /secrets
    invalidateQueryCache("s1", "/api/projects/proj-alpha/secrets");

    expect(await dedupedRead("s1", "/api/projects/proj-alpha/secrets", f1)).toBe("v2");
    expect(await dedupedRead("s1", "/api/projects/proj-alpha/config-files", f2)).toBe("cfg-1");
    expect(await dedupedRead("s2", "/api/projects/proj-alpha/secrets", f3)).toBe("other-1");
    expect(f1).toHaveBeenCalledTimes(2);
    expect(f2).toHaveBeenCalledTimes(1);
    expect(f3).toHaveBeenCalledTimes(1);

    // 仅按 routePrefix 失效跨作用域的 /secrets
    invalidateQueryCache(undefined, "/api/projects/proj-alpha/secrets");
    expect(await dedupedRead("s2", "/api/projects/proj-alpha/secrets", f3)).toBe("other-2");
    expect(f3).toHaveBeenCalledTimes(2);
  });

  it("在途期间触发失效时，旧请求迟到结果不会污染后续新请求缓存", async () => {
    const staleDeferred = createDeferred<string>();
    const freshDeferred = createDeferred<string>();

    const staleReq = dedupedRead("s1", "/api/plans/1", () => staleDeferred.promise);
    invalidateQueryCache("s1", "/api/plans/");
    const freshReq = dedupedRead("s1", "/api/plans/1", () => freshDeferred.promise);

    // 新请求先返回并写入缓存
    freshDeferred.resolve("fresh-data");
    expect(await freshReq).toBe("fresh-data");

    // 旧请求后到达，不得覆盖缓存
    staleDeferred.resolve("stale-data");
    expect(await staleReq).toBe("stale-data");

    const spy = vi.fn(async () => "should-not-run");
    expect(await dedupedRead("s1", "/api/plans/1", spy)).toBe("fresh-data");
    expect(spy).not.toHaveBeenCalled();
  });

  it("force 选项会跳过短窗缓存与旧在途请求并触发重新读取", async () => {
    const fetcher = vi
      .fn<() => Promise<number>>()
      .mockResolvedValueOnce(10)
      .mockResolvedValueOnce(20);

    expect(await dedupedRead("s1", "/api/status", fetcher)).toBe(10);
    expect(await dedupedRead("s1", "/api/status", fetcher, { force: true })).toBe(20);
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("请求失败时不会缓存错误，下一次读取会正常重试", async () => {
    const fetcher = vi
      .fn<() => Promise<string>>()
      .mockRejectedValueOnce(new Error("hub_unavailable"))
      .mockResolvedValueOnce("recovered");

    await expect(dedupedRead("s1", "/api/health", fetcher)).rejects.toThrow("hub_unavailable");
    expect(getQueryCacheStats()).toEqual({ cachedCount: 0, inFlightCount: 0 });

    const retry = await dedupedRead("s1", "/api/health", fetcher);
    expect(retry).toBe("recovered");
    expect(fetcher).toHaveBeenCalledTimes(2);
  });

  it("ttlMs 为 0 时仅合并并发请求但不保留完成态缓存", async () => {
    const deferred = createDeferred<string>();
    const fetcher = vi
      .fn<() => Promise<string>>()
      .mockImplementationOnce(() => deferred.promise)
      .mockResolvedValueOnce("second");

    const firstReq = dedupedRead("s1", "/api/live", fetcher, { ttlMs: 0 });
    const secondReq = dedupedRead("s1", "/api/live", fetcher, { ttlMs: 0 });
    expect(fetcher).toHaveBeenCalledTimes(1);

    deferred.resolve("first");
    expect(await Promise.all([firstReq, secondReq])).toEqual(["first", "first"]);
    expect(getQueryCacheStats().cachedCount).toBe(0);

    expect(await dedupedRead("s1", "/api/live", fetcher, { ttlMs: 0 })).toBe("second");
    expect(fetcher).toHaveBeenCalledTimes(2);
  });
});
