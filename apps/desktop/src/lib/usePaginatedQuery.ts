import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import type { Hub } from "../useHub";

export interface PaginatedResponse<T> {
  items?: T[];
  next_cursor?: string | null;
  total_count?: number;
}

export type QueryParamValue = string | number | boolean | null | undefined;

export interface UsePaginatedQueryOptions<T> {
  hub: Hub;
  /** 不带 query string 的接口路径，例如 `/api/projects/${id}/tasks`。 */
  path: string;
  /** 除 `after` 与 `limit` 外的筛选参数。 */
  params?: Record<string, QueryParamValue>;
  /** 单页条数，默认 20。 */
  limit?: number;
  /** 为 false 时不发起请求。 */
  enabled?: boolean;
  /** 联动 `hub.domainRevs` 触发静默刷新首页。 */
  refreshKey?: number | string;
  /** 读取每条记录的唯一标识。 */
  getId: (item: T) => string;
  /** 可选：读取记录版本号，防止延迟返回的旧页覆盖本地已更新的数据。 */
  getVersion?: (item: T) => number;
  /** 可选：收到删除事件的对象 ID 集合，命中时立即从列表移除。 */
  deletedIds?: ReadonlySet<string>;
}

export interface PaginatedQueryResult<T, P extends PaginatedResponse<T> = PaginatedResponse<T>> {
  items: T[];
  nextCursor: string | null;
  totalCount: number | null;
  loading: boolean;
  refreshing: boolean;
  loadingMore: boolean;
  error: string;
  lastPage: P | null;
  refresh: () => void;
  loadMore: () => Promise<void>;
  patchItem: (item: T) => void;
  removeItem: (id: string) => void;
}

function serializeParams(params?: Record<string, QueryParamValue>): string {
  if (!params) return "";
  const entries = Object.entries(params)
    .filter(([, v]) => v !== undefined && v !== null && String(v).trim() !== "")
    .sort(([a], [b]) => a.localeCompare(b));
  return entries.map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`).join("&");
}

function buildRoute(path: string, serializedParams: string, limit: number, after?: string | null): string {
  const parts: string[] = [];
  if (serializedParams) parts.push(serializedParams);
  parts.push(`limit=${encodeURIComponent(String(limit))}`);
  if (after) parts.push(`after=${encodeURIComponent(after)}`);
  return `${path}?${parts.join("&")}`;
}

export function usePaginatedQuery<T, P extends PaginatedResponse<T> = PaginatedResponse<T>>({
  hub,
  path,
  params,
  limit = 20,
  enabled = true,
  refreshKey = 0,
  getId,
  getVersion,
  deletedIds,
}: UsePaginatedQueryOptions<T>): PaginatedQueryResult<T, P> {
  const serializedParams = useMemo(() => serializeParams(params), [params]);
  const resetKey = `${hub.generation ?? ""}\0${hub.scopeEpoch}\0${path}\0${serializedParams}\0${limit}`;

  const [items, setItems] = useState<T[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [totalCount, setTotalCount] = useState<number | null>(null);
  const [lastPage, setLastPage] = useState<P | null>(null);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [manualTick, setManualTick] = useState(0);

  const hubRef = useRef(hub);
  hubRef.current = hub;
  const getIdRef = useRef(getId);
  getIdRef.current = getId;
  const getVersionRef = useRef(getVersion);
  getVersionRef.current = getVersion;
  const deletedIdsRef = useRef(deletedIds);
  deletedIdsRef.current = deletedIds;

  const reqSeqRef = useRef(0);
  const hasLoadedRef = useRef(false);
  const hasExtraPagesRef = useRef(false);
  const manualResetRef = useRef(false);
  const nextCursorRef = useRef<string | null>(null);
  nextCursorRef.current = nextCursor;
  const loadingMoreRef = useRef(false);
  loadingMoreRef.current = loadingMore;
  const lastResetKeyRef = useRef(resetKey);

  if (lastResetKeyRef.current !== resetKey) {
    lastResetKeyRef.current = resetKey;
    hasLoadedRef.current = false;
    hasExtraPagesRef.current = false;
  }

  useEffect(() => {
    ++reqSeqRef.current;
    hasLoadedRef.current = false;
    hasExtraPagesRef.current = false;
    setItems([]);
    setNextCursor(null);
    setTotalCount(null);
    setLastPage(null);
    setLoading(false);
    setRefreshing(false);
    setLoadingMore(false);
    setError("");
  }, [resetKey]);

  // 收到删除事件时即时清除对应条目。
  useEffect(() => {
    if (!deletedIds || deletedIds.size === 0) return;
    setItems(prev => {
      const next = prev.filter(item => !deletedIds.has(getIdRef.current(item)));
      if (next.length === prev.length) return prev;
      const removed = prev.length - next.length;
      setTotalCount(count => (count === null ? null : Math.max(0, count - removed)));
      return next;
    });
  }, [deletedIds]);

  const mergeIncoming = useCallback(
    (previous: T[], incoming: T[], preserveExtraTail: boolean): T[] => {
      const idOf = getIdRef.current;
      const versionOf = getVersionRef.current;
      const deleted = deletedIdsRef.current;

      const prevById = new Map<string, T>();
      for (const item of previous) prevById.set(idOf(item), item);

      const mergedHead: T[] = [];
      const seen = new Set<string>();
      for (const raw of incoming) {
        const id = idOf(raw);
        if (deleted?.has(id) || seen.has(id)) continue;
        seen.add(id);
        const existing = prevById.get(id);
        if (existing && versionOf && versionOf(existing) > versionOf(raw)) {
          mergedHead.push(existing);
        } else {
          mergedHead.push(raw);
        }
      }

      if (!preserveExtraTail) return mergedHead;

      const tail: T[] = [];
      for (const item of previous) {
        const id = idOf(item);
        if (seen.has(id) || deleted?.has(id)) continue;
        seen.add(id);
        tail.push(item);
      }
      return [...mergedHead, ...tail];
    },
    [],
  );

  useEffect(() => {
    const canRun = enabled && Boolean(hubRef.current.generation) && Boolean(path);
    if (!canRun) {
      setLoading(false);
      setRefreshing(false);
      return;
    }

    let mounted = true;
    const seq = ++reqSeqRef.current;
    const isCurrent = () => mounted && reqSeqRef.current === seq;
    const isManualReset = manualResetRef.current;
    manualResetRef.current = false;
    const preserveTail = hasExtraPagesRef.current && !isManualReset;

    if (hasLoadedRef.current) {
      setRefreshing(true);
    } else {
      setLoading(true);
      setError("");
    }

    const route = buildRoute(path, serializedParams, limit);
    void hubRef.current
      .query<P>(route, isCurrent)
      .then(page => {
        if (!isCurrent()) return;
        const pageItems = page.items ?? [];
        hasLoadedRef.current = true;
        if (isManualReset) hasExtraPagesRef.current = false;
        setLastPage(page);
        setItems(prev => mergeIncoming(prev, pageItems, preserveTail));
        if (!preserveTail) {
          setNextCursor(page.next_cursor ?? null);
        }
        if (typeof page.total_count === "number") {
          setTotalCount(page.total_count);
        }
        setError("");
      })
      .catch(reason => {
        if (!isCurrent() || sessionChanged(reason)) return;
        setError(codeOf(reason));
      })
      .finally(() => {
        if (!isCurrent()) return;
        setLoading(false);
        setRefreshing(false);
      });

    return () => {
      mounted = false;
    };
  }, [resetKey, enabled, path, serializedParams, limit, refreshKey, manualTick, mergeIncoming]);

  const refresh = useCallback(() => {
    manualResetRef.current = true;
    setManualTick(n => n + 1);
  }, []);

  const loadMore = useCallback(async () => {
    const cursor = nextCursorRef.current;
    if (!enabled || !path || !cursor || loadingMoreRef.current || !hubRef.current.generation) return;

    const seq = ++reqSeqRef.current;
    const isCurrent = () => reqSeqRef.current === seq;
    setLoadingMore(true);
    setError("");
    try {
      const route = buildRoute(path, serializedParams, limit, cursor);
      const page = await hubRef.current.query<P>(route, isCurrent);
      if (!isCurrent()) return;
      const incoming = page.items ?? [];
      hasExtraPagesRef.current = true;
      setLastPage(page);
      setItems(prev => {
        const idOf = getIdRef.current;
        const versionOf = getVersionRef.current;
        const deleted = deletedIdsRef.current;
        const byId = new Map<string, number>();
        const next = prev.filter(item => !deleted?.has(idOf(item)));
        next.forEach((item, idx) => byId.set(idOf(item), idx));

        for (const raw of incoming) {
          const id = idOf(raw);
          if (deleted?.has(id)) continue;
          const idx = byId.get(id);
          if (idx === undefined) {
            byId.set(id, next.length);
            next.push(raw);
          } else if (!versionOf || versionOf(raw) >= versionOf(next[idx])) {
            next[idx] = raw;
          }
        }
        return next;
      });
      setNextCursor(page.next_cursor ?? null);
      if (typeof page.total_count === "number") {
        setTotalCount(page.total_count);
      }
    } catch (reason) {
      if (!isCurrent() || sessionChanged(reason)) return;
      setError(codeOf(reason));
    } finally {
      if (isCurrent()) setLoadingMore(false);
    }
  }, [enabled, path, serializedParams, limit]);

  const patchItem = useCallback((incoming: T) => {
    const idOf = getIdRef.current;
    const versionOf = getVersionRef.current;
    const id = idOf(incoming);
    if (deletedIdsRef.current?.has(id)) return;
    setItems(prev => {
      const idx = prev.findIndex(item => idOf(item) === id);
      if (idx === -1) return [incoming, ...prev];
      if (versionOf && versionOf(prev[idx]) > versionOf(incoming)) return prev;
      const next = [...prev];
      next[idx] = incoming;
      return next;
    });
  }, []);

  const removeItem = useCallback((id: string) => {
    const idOf = getIdRef.current;
    setItems(prev => {
      const next = prev.filter(item => idOf(item) !== id);
      if (next.length === prev.length) return prev;
      setTotalCount(count => (count === null ? null : Math.max(0, count - 1)));
      return next;
    });
  }, []);

  return {
    items,
    nextCursor,
    totalCount,
    loading,
    refreshing,
    loadingMore,
    error,
    lastPage,
    refresh,
    loadMore,
    patchItem,
    removeItem,
  };
}
