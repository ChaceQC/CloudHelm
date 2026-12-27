/**
 * 桌面端只读查询去重与短窗共享缓存。
 *
 * 用于合并同一会话作用域下并发或短时间内重复触发的相同 GET 请求
 * （例如部署完成后多个视图几乎同时刷新同一计划、密钥或配置列表），
 * 并在会话切换、项目切换、同步域更新或主动强制刷新时精确失效。
 */

export const DEFAULT_QUERY_CACHE_TTL_MS = 600;

const MAX_CACHE_ENTRIES = 256;

export interface DedupedReadOptions {
  /** 短窗复用时长（毫秒），默认 600ms；设为 0 或负数时仅做在途去重、不保留完成态缓存。 */
  ttlMs?: number;
  /** 为 true 时跳过短窗缓存与旧在途请求，强制发起一次新的读取。 */
  force?: boolean;
}

export interface QueryCacheStats {
  cachedCount: number;
  inFlightCount: number;
}

interface CacheEntry<T = unknown> {
  scopeKey: string;
  route: string;
  value: T;
  expiresAt: number;
}

interface InFlightEntry<T = unknown> {
  scopeKey: string;
  route: string;
  promise: Promise<T>;
  invalidated: boolean;
}

const cacheStore = new Map<string, CacheEntry>();
const inFlightStore = new Map<string, InFlightEntry>();

function buildCacheKey(scopeKey: string, route: string): string {
  return `${scopeKey}\0${route}`;
}

function pruneExpired(now: number): void {
  for (const [key, entry] of cacheStore.entries()) {
    if (entry.expiresAt <= now) {
      cacheStore.delete(key);
    }
  }
}

function enforceCapacity(now: number): void {
  if (cacheStore.size < MAX_CACHE_ENTRIES) return;
  pruneExpired(now);
  while (cacheStore.size >= MAX_CACHE_ENTRIES) {
    const oldestKey = cacheStore.keys().next().value;
    if (oldestKey === undefined) break;
    cacheStore.delete(oldestKey);
  }
}

function matchesFilter(
  entry: { scopeKey: string; route: string },
  scopeKey?: string,
  routePrefix?: string,
): boolean {
  const hasScope = scopeKey !== undefined && scopeKey !== "";
  const hasPrefix = routePrefix !== undefined && routePrefix !== "";
  if (hasScope && entry.scopeKey !== scopeKey) return false;
  if (hasPrefix && !entry.route.startsWith(routePrefix)) return false;
  return true;
}

/**
 * 按 `scopeKey + route` 执行在途去重与短窗共享读取。
 *
 * - 若存在未过期的短窗缓存且未指定 `force`，直接返回缓存结果；
 * - 若同一键已有在途请求且未指定 `force`，直接复用该 Promise；
 * - 请求失败不缓存，后续调用会自动重试；
 * - 若请求在途期间被 `invalidateQueryCache` / `clearQueryCache` 失效，
 *   其迟到结果不会回写缓存，也不会覆盖后续新发起的请求。
 */
export function dedupedRead<T>(
  scopeKey: string,
  route: string,
  fetcher: () => Promise<T>,
  options?: DedupedReadOptions,
): Promise<T> {
  const ttlMs = options?.ttlMs ?? DEFAULT_QUERY_CACHE_TTL_MS;
  const force = Boolean(options?.force);
  const key = buildCacheKey(scopeKey, route);
  const now = Date.now();

  if (force) {
    cacheStore.delete(key);
    const existingFlight = inFlightStore.get(key);
    if (existingFlight) {
      existingFlight.invalidated = true;
      inFlightStore.delete(key);
    }
  } else {
    const cached = cacheStore.get(key);
    if (cached) {
      if (cached.expiresAt > now) {
        return Promise.resolve(cached.value as T);
      }
      cacheStore.delete(key);
    }

    const active = inFlightStore.get(key);
    if (active && !active.invalidated) {
      return active.promise as Promise<T>;
    }
  }

  let entryRef!: InFlightEntry<T>;
  let rawPromise: Promise<T>;
  try {
    rawPromise = Promise.resolve(fetcher());
  } catch (error) {
    return Promise.reject(error);
  }

  const runPromise = rawPromise
    .then((result) => {
      if (!entryRef.invalidated && ttlMs > 0) {
        const settledAt = Date.now();
        enforceCapacity(settledAt);
        // 重新插入以维持近似 FIFO/LRU 淘汰顺序
        cacheStore.delete(key);
        cacheStore.set(key, {
          scopeKey,
          route,
          value: result,
          expiresAt: settledAt + ttlMs,
        });
      }
      return result;
    })
    .finally(() => {
      if (inFlightStore.get(key) === entryRef) {
        inFlightStore.delete(key);
      }
    });

  entryRef = {
    scopeKey,
    route,
    promise: runPromise,
    invalidated: false,
  };
  inFlightStore.set(key, entryRef);

  return runPromise;
}

/**
 * 精确失效匹配条件的短窗缓存与在途去重记录。
 *
 * - 均不传（或均为空串）时清空全部记录；
 * - 仅传 `scopeKey` 时清空该会话/项目作用域下的全部查询；
 * - 仅传 `routePrefix` 时清空所有作用域下匹配该路径前缀的查询；
 * - 同时传入时仅失效同时满足两者的查询。
 */
export function invalidateQueryCache(scopeKey?: string, routePrefix?: string): void {
  const hasScope = scopeKey !== undefined && scopeKey !== "";
  const hasPrefix = routePrefix !== undefined && routePrefix !== "";
  if (!hasScope && !hasPrefix) {
    clearQueryCache();
    return;
  }

  for (const [key, entry] of cacheStore.entries()) {
    if (matchesFilter(entry, scopeKey, routePrefix)) {
      cacheStore.delete(key);
    }
  }

  for (const [key, entry] of inFlightStore.entries()) {
    if (matchesFilter(entry, scopeKey, routePrefix)) {
      entry.invalidated = true;
      inFlightStore.delete(key);
    }
  }
}

/** 清空全部查询缓存并作废所有当前在途去重槽位。 */
export function clearQueryCache(): void {
  cacheStore.clear();
  for (const entry of inFlightStore.values()) {
    entry.invalidated = true;
  }
  inFlightStore.clear();
}

/** 返回当前缓存与在途请求计数（便于诊断与测试校验）。 */
export function getQueryCacheStats(): QueryCacheStats {
  pruneExpired(Date.now());
  return {
    cachedCount: cacheStore.size,
    inFlightCount: inFlightStore.size,
  };
}
