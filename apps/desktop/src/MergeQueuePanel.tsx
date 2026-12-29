import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { IconGitMerge, IconPlus, IconRefresh, IconSearch } from "./components/Icons";
import { MergeEnqueueModal } from "./components/MergeEnqueueModal";
import { MergeQueueDetail, type MergedEntryNotice } from "./components/MergeQueueDetail";
import { ActionButton, EmptyState, ErrorNotice, StatusBadge, TimeText } from "./components/Primitives";
import { shortenId } from "./lib/format";
import type { AppNavigation, MergeQueueJumpTarget } from "./lib/navigation";
import { useScopedQuery } from "./lib/useScopedQuery";
import "./styles/merge-test.css";
import type { MergeQueueEntry, MergeQueuePage, MergeQueueView, TaskPage } from "./types";
import type { Hub } from "./useHub";

type QueueFilter = "all" | "awaiting_evidence" | "conflict" | "active" | "merged" | "withdrawn";
const PAGE_LIMIT = 50;

interface ExtraPageState {
  basePage: MergeQueuePage;
  items: MergeQueueEntry[];
  nextCursor: number | null;
  hasMore: boolean;
  total: number;
}

function branchOf(entry: MergeQueueEntry): string {
  return entry.source?.target_branch || "默认分支";
}

function queueGroupKey(entry: MergeQueueEntry): string {
  return `${entry.source?.source_id ?? ""}::${branchOf(entry)}`;
}

function isTerminalMergeState(state: MergeQueueEntry["state"]): boolean {
  return state === "merged" || state === "withdrawn";
}

function normalizePage(raw: MergeQueuePage | MergeQueueEntry[]): MergeQueuePage {
  if (Array.isArray(raw)) {
    return { items: raw, next_cursor: null, has_more: false, total: raw.length };
  }
  return {
    items: Array.isArray(raw.items) ? raw.items : [],
    next_cursor: raw.next_cursor ?? null,
    has_more: Boolean(raw.has_more),
    total: typeof raw.total === "number" ? raw.total : (raw.items?.length ?? 0),
  };
}

export function MergeQueuePanel({
  hub,
  jumpTarget,
  nav,
}: {
  hub: Hub;
  jumpTarget?: MergeQueueJumpTarget | null;
  nav: AppNavigation;
}) {
  const [selectedId, setSelectedId] = useState("");
  const [manualId, setManualId] = useState("");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<QueueFilter>("all");
  const [branchFilter, setBranchFilter] = useState("");
  const [extraState, setExtraState] = useState<ExtraPageState | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadMoreError, setLoadMoreError] = useState("");
  const [enqueueOpen, setEnqueueOpen] = useState(false);
  const [enqueueTaskId, setEnqueueTaskId] = useState<string | undefined>(undefined);
  const [mergedNotice, setMergedNotice] = useState<MergedEntryNotice | null>(null);
  const lastNonce = useRef(0);
  const loadMoreSeqRef = useRef(0);
  const lastPendingEntryRef = useRef<{
    entryId: string;
    taskId: string;
    taskTitle: string;
    targetBranch?: string | null;
  } | null>(null);
  const projectId = hub.project?.project_id ?? "";

  // 后端不传 state 默认返回活跃队列；查看历史已合入/已撤回时按精确 state 查询
  const queryState = filter === "merged" || filter === "withdrawn" ? filter : undefined;

  const buildRoute = (cursor?: number | null, stateOverride?: string | null, limitOverride = PAGE_LIMIT) => {
    const params = new URLSearchParams();
    params.set("limit", String(limitOverride));
    if (branchFilter) params.set("target_branch", branchFilter);
    const effectiveState = stateOverride === undefined ? queryState : stateOverride;
    if (effectiveState) params.set("state", effectiveState);
    if (cursor !== undefined && cursor !== null) params.set("cursor", String(cursor));
    return `/api/projects/${encodeURIComponent(projectId)}/merge-queue?${params.toString()}`;
  };

  const firstPageRoute = buildRoute();
  const {
    data: firstPage,
    loading,
    refreshing,
    error,
    refreshError,
    reload: reloadFirstPage,
  } = useScopedQuery<MergeQueuePage>({
    hub,
    enabled: Boolean(projectId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${branchFilter}\0${queryState ?? ""}`,
    deps: [hub.domainRevs.mergeQueue],
    fetcher: async isCurrent => {
      const raw = await hub.query<MergeQueuePage | MergeQueueEntry[]>(firstPageRoute, isCurrent);
      return normalizePage(raw);
    },
  });

  const countsQuery = useScopedQuery<{ pending: number; merged: number; withdrawn: number }>({
    hub,
    enabled: Boolean(projectId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${branchFilter}\0mq-counts`,
    deps: [hub.domainRevs.mergeQueue],
    fetcher: async isCurrent => {
      const [pendingRaw, mergedRaw, withdrawnRaw] = await Promise.all([
        hub.query<MergeQueuePage | MergeQueueEntry[]>(buildRoute(null, null, 1), isCurrent),
        hub.query<MergeQueuePage | MergeQueueEntry[]>(buildRoute(null, "merged", 1), isCurrent),
        hub.query<MergeQueuePage | MergeQueueEntry[]>(buildRoute(null, "withdrawn", 1), isCurrent),
      ]);
      return {
        pending: normalizePage(pendingRaw).total,
        merged: normalizePage(mergedRaw).total,
        withdrawn: normalizePage(withdrawnRaw).total,
      };
    },
  });

  const reloadList = () => {
    reloadFirstPage();
    countsQuery.reload();
  };

  useEffect(() => {
    loadMoreSeqRef.current += 1;
    setLoadingMore(false);
    setLoadMoreError("");
    setExtraState(null);
    lastPendingEntryRef.current = null;
  }, [projectId, branchFilter, queryState, hub.generation]);

  useEffect(() => {
    setMergedNotice(null);
  }, [projectId, branchFilter, hub.generation]);

  const activeExtra = firstPage && extraState?.basePage === firstPage ? extraState : null;
  const entries = useMemo(() => {
    if (!firstPage) return [];
    if (!activeExtra || activeExtra.items.length === 0) return firstPage.items;
    const seen = new Set(firstPage.items.map(item => item.entry_id));
    return [...firstPage.items, ...activeExtra.items.filter(item => !seen.has(item.entry_id))];
  }, [firstPage, activeExtra]);

  const nextCursor = activeExtra ? activeExtra.nextCursor : (firstPage?.next_cursor ?? null);
  const hasMore = activeExtra ? activeExtra.hasMore : Boolean(firstPage?.has_more);
  const total = activeExtra ? activeExtra.total : (firstPage?.total ?? 0);

  const tasksPageQuery = useScopedQuery<TaskPage>({
    hub,
    route: projectId ? `/api/projects/${encodeURIComponent(projectId)}/tasks?limit=100` : undefined,
    enabled: Boolean(projectId && hub.availableActions.includes("resource.read")),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0mq-task-titles`,
    deps: [hub.domainRevs.tasks],
  });

  const taskTitleMap = useMemo(
    () => new Map((tasksPageQuery.data?.items ?? []).map(t => [t.task_id, t.title])),
    [tasksPageQuery.data],
  );

  const loadMore = () => {
    if (!projectId || !firstPage || !hasMore || nextCursor === null || loadingMore) return;
    const seq = ++loadMoreSeqRef.current;
    const snapshotBase = firstPage;
    setLoadingMore(true);
    setLoadMoreError("");
    void hub.query<MergeQueuePage | MergeQueueEntry[]>(
      buildRoute(nextCursor),
      () => loadMoreSeqRef.current === seq,
    ).then(raw => {
      if (loadMoreSeqRef.current !== seq) return;
      const page = normalizePage(raw);
      setExtraState(prev => {
        const priorItems = prev && prev.basePage === snapshotBase ? prev.items : [];
        const seen = new Set([
          ...snapshotBase.items.map(item => item.entry_id),
          ...priorItems.map(item => item.entry_id),
        ]);
        return {
          basePage: snapshotBase,
          items: [...priorItems, ...page.items.filter(item => !seen.has(item.entry_id))],
          nextCursor: page.next_cursor,
          hasMore: page.has_more,
          total: page.total,
        };
      });
    }).catch(reason => {
      if (loadMoreSeqRef.current === seq && !sessionChanged(reason)) {
        setLoadMoreError(codeOf(reason));
      }
    }).finally(() => {
      if (loadMoreSeqRef.current === seq) setLoadingMore(false);
    });
  };

  useEffect(() => {
    if (!jumpTarget || jumpTarget.nonce === lastNonce.current) return;
    lastNonce.current = jumpTarget.nonce;
    setSelectedId(jumpTarget.entryId ?? "");
    setManualId(jumpTarget.entryId ?? "");
    setSearch(jumpTarget.entryId ? "" : jumpTarget.taskId ?? "");
    setFilter("all");
    setBranchFilter("");
    setMergedNotice(null);
  }, [jumpTarget?.nonce]);

  const knownBranches = useMemo(() => {
    const set = new Set<string>();
    for (const item of entries) {
      if (item.source?.target_branch) set.add(item.source.target_branch);
    }
    if (branchFilter) set.add(branchFilter);
    return [...set].sort();
  }, [entries, branchFilter]);

  const rankByEntry = useMemo(() => {
    const counters = new Map<string, number>();
    const map = new Map<string, number>();
    for (const item of entries) {
      if (isTerminalMergeState(item.state)) continue;
      const key = queueGroupKey(item);
      const next = (counters.get(key) ?? 0) + 1;
      counters.set(key, next);
      map.set(item.entry_id, next);
    }
    return map;
  }, [entries]);

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase();
    return entries.filter(item => {
      if (filter === "awaiting_evidence" && item.state !== "awaiting_evidence") return false;
      if (filter === "conflict" && item.state !== "conflict") return false;
      if (filter === "active" && !["queued", "preparing", "applying"].includes(item.state)) return false;
      if (filter === "merged" && item.state !== "merged") return false;
      if (filter === "withdrawn" && item.state !== "withdrawn") return false;
      const taskTitle = taskTitleMap.get(item.task_id) ?? "";
      const haystack = `${taskTitle} ${item.entry_id} ${item.task_id} ${item.candidate.candidate_id} ${item.state} ${item.source?.target_branch ?? ""} ${item.source?.source_prefix ?? ""}`.toLowerCase();
      return !q || haystack.includes(q);
    });
  }, [entries, search, filter, taskTitleMap]);

  const grouped = useMemo(() => {
    const map = new Map<string, { branch: string; sourceId: string; prefix: string; items: MergeQueueEntry[] }>();
    for (const item of filtered) {
      const key = queueGroupKey(item);
      let group = map.get(key);
      if (!group) {
        group = {
          branch: branchOf(item),
          sourceId: item.source?.source_id ?? "",
          prefix: item.source?.source_prefix ?? "",
          items: [],
        };
        map.set(key, group);
      }
      group.items.push(item);
    }
    return [...map.values()];
  }, [filtered]);

  const activeEntryId = selectedId || filtered[0]?.entry_id || "";
  const queueRank = activeEntryId ? (rankByEntry.get(activeEntryId) ?? null) : null;

  const pendingCount = !queryState && firstPage ? firstPage.total : (countsQuery.data?.pending ?? 0);
  const mergedCount = queryState === "merged" && firstPage ? firstPage.total : (countsQuery.data?.merged ?? 0);
  const withdrawnCount = queryState === "withdrawn" && firstPage ? firstPage.total : (countsQuery.data?.withdrawn ?? 0);
  const awaitingCount = !queryState ? entries.filter(i => i.state === "awaiting_evidence").length : 0;
  const conflictCount = !queryState ? entries.filter(i => i.state === "conflict").length : 0;
  const executingCount = !queryState ? entries.filter(i => ["queued", "preparing", "applying"].includes(i.state)).length : 0;

  // 记住当前在「待处理」列表中查看的条目；一旦它自动通过验收并合入移出列表，立即查证并在右侧给出合入成功提示卡
  useEffect(() => {
    if (queryState || loading || !firstPage) return;
    if (activeEntryId) {
      const currentItem = entries.find(item => item.entry_id === activeEntryId);
      if (currentItem && !isTerminalMergeState(currentItem.state)) {
        lastPendingEntryRef.current = {
          entryId: currentItem.entry_id,
          taskId: currentItem.task_id,
          taskTitle: taskTitleMap.get(currentItem.task_id) ?? `任务 ${shortenId(currentItem.task_id, 10, 4)}`,
          targetBranch: currentItem.source?.target_branch ?? null,
        };
        return;
      }
    }
    const prev = lastPendingEntryRef.current;
    if (!prev) return;
    const stillInPending = entries.some(item => item.entry_id === prev.entryId);
    if (stillInPending) return;
    lastPendingEntryRef.current = null;
    let alive = true;
    void hub.query<MergeQueueView>(`/api/merge-queue/${encodeURIComponent(prev.entryId)}`, () => alive)
      .then(detail => {
        if (!alive || detail.entry.state !== "merged") return;
        setMergedNotice({
          entryId: detail.entry.entry_id,
          taskId: detail.entry.task_id,
          taskTitle: prev.taskTitle,
          targetBranch: detail.entry.source?.target_branch ?? prev.targetBranch,
          verificationReportId: detail.entry.verification_report_id,
          buildOperationId: detail.entry.build_operation_id,
          mergedCommit: detail.attempt?.snapshot?.candidate_commit ?? null,
        });
        setSelectedId(cur => (cur === prev.entryId ? "" : cur));
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [queryState, loading, firstPage, entries, activeEntryId, taskTitleMap, hub]);

  const emptyCopy = filter === "merged"
    ? { title: "暂无已合入记录", description: "完成代码审查并合入目标分支后，历史记录会显示在这里。" }
    : filter === "withdrawn"
      ? { title: "暂无已撤回记录", description: "撤回的合并队列条目会保留在这里，便于随时查阅。" }
      : entries.length === 0
        ? { title: "当前无待处理合并条目", description: "点击「候选入队」提交候选版本，或切换「已合入 / 已撤回」查看历史记录。" }
        : { title: "无匹配条目", description: "尝试清空搜索关键词或切换其他状态筛选。" };

  return (
    <div className="ch-split">
      <section className="ch-list-pane" aria-label="项目合并队列列表">
        <div className="ch-list-header">
          <div className="ch-list-title-row">
            <div className="ch-row ch-gap-xs" style={{ alignItems: "baseline" }}>
              <h1 className="ch-list-title">合并队列</h1>
              <span className="ch-list-count">{filtered.length}/{total || entries.length}</span>
            </div>
            <div className="ch-btn-group">
              <button
                type="button"
                className="ch-btn ch-btn-ghost ch-btn-icon"
                onClick={reloadList}
                disabled={loading || refreshing}
                aria-label="刷新列表"
                title={refreshing ? "正在刷新…" : "刷新列表"}
              >
                <IconRefresh size={13} />
              </button>
              <ActionButton
                variant="primary"
                size="sm"
                disabled={!hub.can("candidate.submit")}
                disabledReason={hub.whyCannot("candidate.submit")}
                onClick={() => { setEnqueueTaskId(jumpTarget?.taskId); setEnqueueOpen(true); }}
              >
                <IconPlus size={13} />
                <span>候选入队</span>
              </ActionButton>
            </div>
          </div>

          <div className="ch-search-box">
            <IconSearch size={13} />
            <input
              className="ch-search-input"
              aria-label="搜索合并队列"
              value={search}
              onChange={e => { setSearch(e.target.value); setSelectedId(""); }}
              placeholder="搜索需求标题、分支或 ID…"
            />
          </div>

          {knownBranches.length > 0 && (
            <label className="ch-field" style={{ gap: 4 }}>
              <select
                className="ch-select ch-select-sm ch-input-mono"
                aria-label="按目标分支筛选"
                value={branchFilter}
                onChange={e => { setBranchFilter(e.target.value); setSelectedId(""); }}
              >
                <option value="">全部目标分支（{knownBranches.length}）</option>
                {knownBranches.map(branch => (
                  <option key={branch} value={branch}>分支 · {branch}</option>
                ))}
              </select>
            </label>
          )}

          <div className="ch-filter-chips">
            {([
              ["all", `待处理 (${pendingCount})`],
              ["awaiting_evidence", awaitingCount > 0 ? `待审查 (${awaitingCount})` : "待审查"],
              ["conflict", conflictCount > 0 ? `冲突 (${conflictCount})` : "冲突"],
              ["active", executingCount > 0 ? `排队/执行 (${executingCount})` : "排队/执行"],
              ["merged", `已合入 (${mergedCount})`],
              ["withdrawn", `已撤回 (${withdrawnCount})`],
            ] as const).map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={`ch-filter-chip ${filter === key ? "active" : ""}`}
                onClick={() => {
                  setMergedNotice(null);
                  setFilter(key);
                  setSelectedId("");
                }}
              >
                {label}
              </button>
            ))}
          </div>

          <details className="ch-disclosure">
            <summary style={{ padding: "5px 8px", fontSize: 12 }}>
              <span>按条目 ID 直接查找</span>
            </summary>
            <form
              className="ch-disclosure-body"
              style={{ display: "flex", gap: 6, padding: 8 }}
              onSubmit={e => {
                e.preventDefault();
                if (manualId.trim()) setSelectedId(manualId.trim());
              }}
            >
              <input
                className="ch-input ch-input-mono"
                style={{ height: 28, fontSize: 12 }}
                aria-label="按条目 ID 查询"
                value={manualId}
                onChange={e => setManualId(e.target.value)}
                placeholder="输入 Entry ID…"
              />
              <button type="submit" className="ch-btn ch-btn-sm" disabled={!manualId.trim()}>查询</button>
            </form>
          </details>
        </div>

        <div className="ch-list-scroll">
          {error && !firstPage && (
            <div style={{ padding: 8 }}>
              <ErrorNotice
                code={error}
                prefix="读取合并队列失败"
                action={(
                  <button type="button" className="ch-btn ch-btn-sm" onClick={reloadList}>
                    重试
                  </button>
                )}
              />
            </div>
          )}
          {refreshError && (
            <div style={{ padding: "8px 8px 4px" }}>
              <ErrorNotice
                tone="warn"
                code={refreshError}
                prefix="刷新合并队列失败"
                action={(
                  <button type="button" className="ch-btn ch-btn-sm" onClick={reloadList}>
                    重试
                  </button>
                )}
              />
            </div>
          )}
          {grouped.map(group => (
            <div key={`${group.sourceId}::${group.branch}`} style={{ display: "flex", flexDirection: "column" }}>
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 6,
                  padding: "6px 12px 4px",
                  fontSize: 12,
                  color: "var(--text-muted)",
                  borderBottom: "1px solid var(--border-subtle)",
                }}
              >
                <span className="ch-mono" style={{ fontWeight: 600 }}>
                  分支 {group.branch}{group.prefix ? ` · 前缀 ${group.prefix}` : ""}
                </span>
                <span>{group.items.length} 条</span>
              </div>
              {group.items.map(item => {
                const rank = rankByEntry.get(item.entry_id);
                const taskTitle = taskTitleMap.get(item.task_id);
                const rankPrefix = rank === 1 ? "#1 队首 · " : rank ? `#${rank} · ` : "";
                return (
                  <button
                    type="button"
                    key={item.entry_id}
                    className={`ch-list-row ${!mergedNotice && activeEntryId === item.entry_id ? "selected" : ""}`}
                    onClick={() => {
                      setMergedNotice(null);
                      setSelectedId(item.entry_id);
                    }}
                  >
                    <div className="ch-row-top">
                      <span className="ch-row-title" title={taskTitle ?? item.task_id}>
                        {rankPrefix}
                        {taskTitle ?? `任务 ${shortenId(item.task_id, 10, 4)}`}
                      </span>
                      <StatusBadge value={item.state} domain="review" />
                    </div>
                    <div className="ch-row-meta">
                      <span className="ch-mono">{shortenId(item.entry_id, 12, 5)}</span>
                      <TimeText value={item.created_at} relativeOnly />
                    </div>
                    <div className="ch-row-meta">
                      <span className="ch-row-sub ch-mono">候选 {shortenId(item.candidate.candidate_id, 10, 4)}</span>
                      <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                        {item.acceptance_mode === "none" && <span className="ch-code-tag">构建核验</span>}
                        {item.review_id && <span className="ch-code-tag">已审查</span>}
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>
          ))}
          {loadMoreError && (
            <div style={{ padding: "4px 8px" }}>
              <ErrorNotice
                tone="warn"
                code={loadMoreError}
                prefix="加载更多条目失败"
                action={(
                  <button type="button" className="ch-btn ch-btn-sm" onClick={loadMore}>
                    重试
                  </button>
                )}
              />
            </div>
          )}
          {hasMore && (
            <div style={{ padding: 10, display: "flex", justifyContent: "center" }}>
              <ActionButton size="sm" disabled={loadingMore} onClick={loadMore}>
                {loadingMore ? "加载中…" : `加载更多（已显示 ${entries.length}/${total}）`}
              </ActionButton>
            </div>
          )}
          {filtered.length === 0 && !loading && !error && (
            <EmptyState
              icon={<IconGitMerge size={18} />}
              title={emptyCopy.title}
              description={emptyCopy.description}
            />
          )}
        </div>
      </section>

      <MergeQueueDetail
        key={mergedNotice ? `merged:${mergedNotice.entryId}` : activeEntryId}
        hub={hub}
        entryId={mergedNotice ? "" : activeEntryId}
        queueRank={mergedNotice ? null : queueRank}
        nav={nav}
        onMutated={reloadList}
        mergedNotice={mergedNotice}
        onEntryMerged={notice => {
          if (!queryState) {
            lastPendingEntryRef.current = null;
            setMergedNotice(notice);
            setSelectedId("");
            reloadList();
          }
        }}
        onViewMergedRecord={id => {
          setMergedNotice(null);
          setFilter("merged");
          setSelectedId(id);
        }}
        onContinueNextPending={
          mergedNotice && filtered.length > 0
            ? () => {
              setMergedNotice(null);
              setSelectedId(filtered[0].entry_id);
            }
            : undefined
        }
        onDismissMergedNotice={() => setMergedNotice(null)}
      />

      {enqueueOpen && (
        <MergeEnqueueModal
          hub={hub}
          initialTaskId={enqueueTaskId}
          close={() => setEnqueueOpen(false)}
          onSuccess={id => {
            setMergedNotice(null);
            setSelectedId(id);
            setSearch("");
            setFilter("all");
            reloadList();
          }}
        />
      )}
    </div>
  );
}
