import { useRef, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { shortenId } from "../lib/format";
import { TASK_STAGE_LABELS } from "../lib/status";
import type { TaskSummaryItem } from "../types";
import type { Hub } from "../useHub";
import { IconPlus, IconRefresh, IconSearch, IconTasks } from "./Icons";
import { ActionButton, EmptyState, ErrorNotice, StatusBadge, TimeText } from "./Primitives";
import { ResizablePane } from "./ResizablePane";

export type TaskFilter = "all" | "active" | "paused" | "waiting_input" | "completed" | "failed" | "cancelled";

export function TaskListPane({
  hub,
  allCount,
  totalCount,
  tasks,
  selectedId,
  search,
  filter,
  loading,
  refreshing,
  loadingMore,
  hasMore,
  error,
  onSearch,
  onFilter,
  onSelect,
  onCreate,
  onLoadMore,
  onRefresh,
}: {
  hub: Hub;
  allCount: number;
  totalCount: number | null;
  tasks: TaskSummaryItem[];
  selectedId?: string;
  search: string;
  filter: TaskFilter;
  loading: boolean;
  refreshing: boolean;
  loadingMore: boolean;
  hasMore: boolean;
  error: string;
  onSearch: (val: string) => void;
  onFilter: (val: TaskFilter) => void;
  onSelect: (id: string) => void;
  onCreate: () => void;
  onLoadMore: () => void;
  onRefresh: () => void;
}) {
  const rowRefs = useRef<Map<string, HTMLButtonElement>>(new Map());

  const focusAndSelect = (index: number) => {
    const target = tasks[index];
    if (!target) return;
    onSelect(target.task_id);
    const btn = rowRefs.current.get(target.task_id);
    btn?.focus({ preventScroll: true });
    btn?.scrollIntoView({ block: "nearest" });
  };

  const handleSearchKeyDown = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing || e.key !== "ArrowDown" || tasks.length === 0) return;
    e.preventDefault();
    const currentIdx = search.trim() ? -1 : tasks.findIndex(t => t.task_id === selectedId);
    focusAndSelect(currentIdx >= 0 ? currentIdx : 0);
  };

  const handleRowKeyDown = (e: ReactKeyboardEvent<HTMLButtonElement>, index: number) => {
    if (tasks.length === 0) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      focusAndSelect(Math.min(tasks.length - 1, index + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      focusAndSelect(Math.max(0, index - 1));
    } else if (e.key === "Home") {
      e.preventDefault();
      focusAndSelect(0);
    } else if (e.key === "End") {
      e.preventDefault();
      focusAndSelect(tasks.length - 1);
    }
  };

  const displayTotal = totalCount ?? allCount;

  return (
    <ResizablePane
      as="section"
      className="ch-list-pane"
      ariaLabel="任务列表"
      storageKey="cloudhelm-width-task-list"
      defaultWidth={316}
      minWidth={240}
      maxWidth={480}
    >
      <div className="ch-list-header">
        <div className="ch-list-title-row">
          <div style={{ display: "flex", alignItems: "baseline", gap: 6 }}>
            <h1 className="ch-list-title">研发任务</h1>
            <span className="ch-list-count">{tasks.length}/{displayTotal}</span>
          </div>
          <div className="ch-btn-group">
            <button
              type="button"
              className="ch-btn ch-btn-sm ch-btn-ghost ch-btn-icon"
              aria-label="刷新任务列表"
              title="刷新任务列表"
              disabled={loading || refreshing}
              onClick={onRefresh}
            >
              <IconRefresh size={13} />
            </button>
            <ActionButton
              variant="primary"
              size="sm"
              disabled={!hub.can("task.command")}
              disabledReason={hub.whyCannot("task.command")}
              onClick={onCreate}
            >
              <IconPlus size={13} />
              <span>新建需求</span>
            </ActionButton>
          </div>
        </div>

        <div className="ch-search-box">
          <IconSearch size={13} />
          <input
            className="ch-search-input"
            aria-label="搜索任务"
            maxLength={80}
            value={search}
            onChange={e => onSearch(e.target.value)}
            onKeyDown={handleSearchKeyDown}
            placeholder="搜索需求标题或编号…"
          />
        </div>

        <div className="ch-filter-chips" role="group" aria-label="按任务状态筛选">
          {([
            ["all", `全部 ${allCount}`],
            ["active", "进行中"],
            ["paused", "已暂停"],
            ["waiting_input", "等待输入"],
            ["completed", "已完成"],
            ["failed", "失败"],
            ["cancelled", "已取消"],
          ] as const).map(([key, label]) => (
            <button
              key={key}
              type="button"
              className={`ch-filter-chip ${filter === key ? "active" : ""}`}
              onClick={() => onFilter(key)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      <div className="ch-list-scroll">
        {error && (
          <div style={{ padding: "8px 10px" }}>
            <ErrorNotice
              code={error}
              prefix="读取任务列表失败"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={onRefresh}>重试</button>}
            />
          </div>
        )}

        {loading && tasks.length === 0 ? (
          <EmptyState icon={<IconTasks size={18} />} title="正在加载任务列表…" />
        ) : (
          <>
            {tasks.map((task, idx) => {
              const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
              const isCancelledOrFailed = task.state === "cancelled" || task.state === "failed";
              const stageLabel = task.state === "cancelled"
                ? "已取消"
                : task.state === "failed"
                  ? "执行失败"
                  : (TASK_STAGE_LABELS[stage] ?? stage);
              const badgeVal = isCancelledOrFailed
                ? task.state
                : stage === "needs_attention"
                  ? "blocked"
                  : stage === "done"
                    ? task.state
                    : "running";

              return (
                <button
                  ref={el => {
                    if (el) rowRefs.current.set(task.task_id, el);
                    else rowRefs.current.delete(task.task_id);
                  }}
                  type="button"
                  key={task.task_id}
                  className={`ch-list-row ${selectedId === task.task_id ? "selected" : ""}`}
                  onClick={() => onSelect(task.task_id)}
                  onKeyDown={e => handleRowKeyDown(e, idx)}
                >
                  <div className="ch-row-top">
                    <span className="ch-row-title">{task.title}</span>
                    <StatusBadge value={badgeVal} domain="task" label={stageLabel} />
                  </div>
                  <div className="ch-row-meta">
                    <span className="ch-row-sub">
                      {shortenId(task.task_id, 10, 4)}
                      {typeof task.work_item_count === "number" && task.work_item_count > 1
                        ? ` · ${task.work_item_count} 项分工`
                        : ""}
                    </span>
                    <TimeText value={task.updated_at || task.created_at} relativeOnly />
                  </div>
                  {task.attention && (
                    <div className="ch-row-meta" style={{ color: "var(--warn-fg)" }}>
                      <span className="ch-row-sub">{task.attention.summary}</span>
                    </div>
                  )}
                </button>
              );
            })}

            {tasks.length === 0 && !error && (
              <EmptyState
                icon={<IconTasks size={18} />}
                title={allCount === 0 && filter === "all" && !search.trim() ? "还没有研发任务" : "没有匹配的任务"}
                description={
                  allCount === 0 && filter === "all" && !search.trim()
                    ? "点击上方「新建需求」，输入标题和目标即可自动开工。"
                    : "试试切换筛选条件或清空搜索词。"
                }
              />
            )}

            {hasMore && (
              <div style={{ padding: "10px 12px", display: "flex", justifyContent: "center" }}>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  style={{ width: "100%" }}
                  disabled={loadingMore}
                  onClick={onLoadMore}
                >
                  {loadingMore ? "加载中…" : `加载更多（已显示 ${tasks.length} / ${displayTotal}）`}
                </button>
              </div>
            )}
          </>
        )}
      </div>
    </ResizablePane>
  );
}
