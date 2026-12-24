import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { IconGitMerge, IconPlus, IconRefresh, IconSearch } from "./components/Icons";
import { MergeEnqueueModal } from "./components/MergeEnqueueModal";
import { MergeQueueDetail } from "./components/MergeQueueDetail";
import { ActionButton, EmptyState, ErrorNotice, StatusBadge, TimeText } from "./components/Primitives";
import { shortenId } from "./lib/format";
import type { AppNavigation, MergeQueueJumpTarget } from "./lib/navigation";
import type { MergeQueueEntry, MergeQueuePage } from "./types";
import type { Hub } from "./useHub";

type QueueFilter = "all" | "awaiting_evidence" | "conflict" | "active";
const PAGE_LIMIT = 50;

function branchOf(entry: MergeQueueEntry): string {
  return entry.source?.target_branch || "默认分支";
}

function queueGroupKey(entry: MergeQueueEntry): string {
  return `${entry.source?.source_id ?? ""}::${branchOf(entry)}`;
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
  const [entries, setEntries] = useState<MergeQueueEntry[]>([]);
  const [total, setTotal] = useState(0);
  const [nextCursor, setNextCursor] = useState<number | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [selectedId, setSelectedId] = useState("");
  const [manualId, setManualId] = useState("");
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<QueueFilter>("all");
  const [branchFilter, setBranchFilter] = useState("");
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [enqueueOpen, setEnqueueOpen] = useState(false);
  const [enqueueTaskId, setEnqueueTaskId] = useState<string | undefined>(undefined);
  const lastNonce = useRef(0);
  const projectId = hub.snapshot?.project.project_id ?? "";

  const buildRoute = (cursor?: number | null) => {
    const params = new URLSearchParams();
    params.set("limit", String(PAGE_LIMIT));
    if (branchFilter) params.set("target_branch", branchFilter);
    if (cursor !== undefined && cursor !== null) params.set("cursor", String(cursor));
    return `/api/projects/${encodeURIComponent(projectId)}/merge-queue?${params.toString()}`;
  };

  const normalizePage = (raw: MergeQueuePage | MergeQueueEntry[]): MergeQueuePage => {
    if (Array.isArray(raw)) {
      return { items: raw, next_cursor: null, has_more: false, total: raw.length };
    }
    return {
      items: Array.isArray(raw.items) ? raw.items : [],
      next_cursor: raw.next_cursor ?? null,
      has_more: Boolean(raw.has_more),
      total: typeof raw.total === "number" ? raw.total : (raw.items?.length ?? 0),
    };
  };

  const loadList = () => {
    if (!projectId) return;
    setLoading(true);
    setError("");
    void hub.query<MergeQueuePage | MergeQueueEntry[]>(buildRoute()).then(raw => {
      const page = normalizePage(raw);
      setEntries(page.items);
      setNextCursor(page.next_cursor);
      setHasMore(page.has_more);
      setTotal(page.total);
    }).catch(reason => {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    }).finally(() => setLoading(false));
  };

  const loadMore = () => {
    if (!projectId || !hasMore || nextCursor === null || loadingMore) return;
    setLoadingMore(true);
    setError("");
    void hub.query<MergeQueuePage | MergeQueueEntry[]>(buildRoute(nextCursor)).then(raw => {
      const page = normalizePage(raw);
      setEntries(prev => {
        const seen = new Set(prev.map(item => item.entry_id));
        return [...prev, ...page.items.filter(item => !seen.has(item.entry_id))];
      });
      setNextCursor(page.next_cursor);
      setHasMore(page.has_more);
      setTotal(page.total);
    }).catch(reason => {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    }).finally(() => setLoadingMore(false));
  };

  useEffect(() => {
    loadList();
  }, [projectId, branchFilter, hub.snapshot?.cursor]);

  useEffect(() => {
    if (!jumpTarget || jumpTarget.nonce === lastNonce.current) return;
    lastNonce.current = jumpTarget.nonce;
    setSelectedId(jumpTarget.entryId ?? "");
    setManualId(jumpTarget.entryId ?? "");
    setSearch(jumpTarget.entryId ? "" : jumpTarget.taskId ?? "");
    setFilter("all");
    setBranchFilter("");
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
      const haystack = `${item.entry_id} ${item.task_id} ${item.candidate.candidate_id} ${item.state} ${item.source?.target_branch ?? ""} ${item.source?.source_prefix ?? ""}`.toLowerCase();
      return !q || haystack.includes(q);
    });
  }, [entries, search, filter]);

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

  return (
    <div className="ch-split">
      <section className="ch-list-pane" aria-label="项目合并队列列表">
        <div className="ch-list-header">
          <div className="ch-list-title-row">
            <div style={{ display: "flex", alignItems: "baseline", gap: 6 }}>
              <h1 className="ch-list-title">合并队列</h1>
              <span className="ch-list-count">{filtered.length}/{total || entries.length}</span>
            </div>
            <div className="ch-btn-group">
              <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={loadList} disabled={loading} title="刷新活跃队列">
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
              placeholder="筛选 Entry / Task / Candidate / 分支…"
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
              ["all", `活跃 ${entries.length}`],
              ["awaiting_evidence", "待审查"],
              ["conflict", "冲突"],
              ["active", "排队/执行"],
            ] as const).map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={`ch-filter-chip ${filter === key ? "active" : ""}`}
                onClick={() => { setFilter(key); setSelectedId(""); }}
              >
                {label}
              </button>
            ))}
          </div>

          <details className="ch-disclosure">
            <summary style={{ padding: "5px 8px", fontSize: 11 }}>
              <span>按 Entry ID 查历史记录（已合入 / 撤回）</span>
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
                style={{ height: 28, fontSize: 11 }}
                aria-label="按历史 Entry ID 查询"
                value={manualId}
                onChange={e => setManualId(e.target.value)}
                placeholder="输入历史 Entry ID…"
              />
              <button type="submit" className="ch-btn ch-btn-sm" disabled={!manualId.trim()}>查询</button>
            </form>
          </details>
        </div>

        <div className="ch-list-scroll">
          {error && <div style={{ padding: 8 }}><ErrorNotice code={error} prefix="读取合并队列失败" /></div>}
          {grouped.map(group => (
            <div key={`${group.sourceId}::${group.branch}`} style={{ display: "flex", flexDirection: "column" }}>
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: 6,
                  padding: "6px 12px 4px",
                  fontSize: 11,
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
                const rank = rankByEntry.get(item.entry_id) ?? 1;
                const taskTitle = hub.tasks.find(t => t.task_id === item.task_id)?.declaration.title;
                return (
                  <button
                    type="button"
                    key={item.entry_id}
                    className={`ch-list-row ${activeEntryId === item.entry_id ? "selected" : ""}`}
                    onClick={() => setSelectedId(item.entry_id)}
                  >
                    <div className="ch-row-top">
                      <span className="ch-row-title">
                        {rank === 1 ? "#1 队首 · " : `#${rank} · `}
                        {taskTitle ?? shortenId(item.task_id, 10, 4)}
                      </span>
                      <StatusBadge value={item.state} />
                    </div>
                    <div className="ch-row-meta">
                      <span className="ch-mono">{shortenId(item.entry_id, 14, 5)}</span>
                      <TimeText value={item.created_at} />
                    </div>
                    <div className="ch-row-meta">
                      <span className="ch-row-sub ch-mono">候选：{shortenId(item.candidate.candidate_id, 12, 5)}</span>
                      <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                        {item.acceptance_mode === "none" && <span className="ch-code-tag">构建核验</span>}
                        {item.review_id && <span className="ch-code-tag">已有审查</span>}
                      </div>
                    </div>
                  </button>
                );
              })}
            </div>
          ))}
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
              title={entries.length === 0 ? "当前无活跃合并条目" : "无匹配条目"}
              description={entries.length === 0
                ? "点击「候选入队」选择工作区保存的候选。任务概览中可查看历史合入和撤回记录。"
                : "尝试清空关键词或切换筛选状态。"}
            />
          )}
        </div>
      </section>

      <MergeQueueDetail
        key={activeEntryId}
        hub={hub}
        entryId={activeEntryId}
        queueRank={queueRank}
        tasks={hub.tasks}
        nav={nav}
        onMutated={loadList}
      />

      {enqueueOpen && (
        <MergeEnqueueModal
          hub={hub}
          tasks={hub.tasks}
          initialTaskId={enqueueTaskId}
          close={() => setEnqueueOpen(false)}
          onSuccess={id => {
            setSelectedId(id);
            setSearch("");
            setFilter("all");
            loadList();
          }}
        />
      )}
    </div>
  );
}
