import { useCallback, useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import type { Hub } from "../useHub";

export interface UseScopedQueryOptions<T> {
  hub: Hub;
  /** 单接口 GET 路由；若提供 fetcher 则可省略。 */
  route?: string;
  /** 自定义异步读取器，适合需要聚合多个接口的页面。 */
  fetcher?: (isCurrent: () => boolean) => Promise<T>;
  /** 为 false 时不发起请求（保留或按 resetKey 重置状态）。 */
  enabled?: boolean;
  /** 仅当对象/作用域切换时改变，用于清空旧对象的展示数据。 */
  resetKey?: string;
  /** 触发静默刷新的依赖数组（如 domainRevs.*）；变化时不清空已有数据。 */
  deps?: readonly unknown[];
}

export interface ScopedQueryResult<T> {
  data: T | undefined;
  /** 首次加载（当前尚无可用数据）。 */
  loading: boolean;
  /** 已有数据时在后台静默刷新。 */
  refreshing: boolean;
  /** 无数据时的阻塞错误；已有数据时不会写入此字段，改由 refreshError 展示弱提示。 */
  error: string;
  /** 已有数据但后台刷新失败时的非破坏性错误提示。 */
  refreshError: string;
  reload: () => void;
  setData: React.Dispatch<React.SetStateAction<T | undefined>>;
}

export function useScopedQuery<T>({
  hub,
  route,
  fetcher,
  enabled = true,
  resetKey,
  deps = [],
}: UseScopedQueryOptions<T>): ScopedQueryResult<T> {
  const baseResetKey = resetKey ?? `${hub.generation ?? ""}\0${route ?? ""}`;
  const effectiveResetKey = `${hub.scopeEpoch}\0${baseResetKey}`;
  const [data, setData] = useState<T | undefined>(undefined);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [refreshError, setRefreshError] = useState("");
  const [manualTick, setManualTick] = useState(0);

  const reqSeqRef = useRef(0);
  const hasDataRef = useRef(false);
  const lastResetKeyRef = useRef(effectiveResetKey);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;
  const hubRef = useRef(hub);
  hubRef.current = hub;

  if (lastResetKeyRef.current !== effectiveResetKey) {
    lastResetKeyRef.current = effectiveResetKey;
    hasDataRef.current = false;
  }

  useEffect(() => {
    setData(undefined);
    setError("");
    setRefreshError("");
    hasDataRef.current = false;
  }, [effectiveResetKey]);

  const reload = useCallback(() => {
    setManualTick(n => n + 1);
  }, []);

  useEffect(() => {
    const canRun = enabled && Boolean(hubRef.current.generation) && Boolean(route || fetcherRef.current);
    if (!canRun) {
      setLoading(false);
      setRefreshing(false);
      return;
    }

    let mounted = true;
    const seq = ++reqSeqRef.current;
    const isCurrent = () => mounted && reqSeqRef.current === seq;
    const hadData = hasDataRef.current;

    if (hadData) {
      setRefreshing(true);
    } else {
      setLoading(true);
      setError("");
    }

    const promise = fetcherRef.current
      ? fetcherRef.current(isCurrent)
      : hubRef.current.query<T>(route!, isCurrent);

    void promise
      .then(next => {
        if (!isCurrent()) return;
        hasDataRef.current = true;
        setData(next);
        setError("");
        setRefreshError("");
      })
      .catch(reason => {
        if (!isCurrent() || sessionChanged(reason)) return;
        const code = codeOf(reason);
        if (hasDataRef.current) {
          setRefreshError(code);
        } else {
          setError(code);
        }
      })
      .finally(() => {
        if (!isCurrent()) return;
        setLoading(false);
        setRefreshing(false);
      });

    return () => {
      mounted = false;
    };
  }, [effectiveResetKey, enabled, route, hub.generation, manualTick, ...deps]);

  return { data, loading, refreshing, error, refreshError, reload, setData };
}
