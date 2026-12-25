import { useEffect, useRef, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { shortenId } from "../lib/format";
import { TASK_STAGE_LABELS } from "../lib/status";
import type { Task } from "../types";
import type { Hub } from "../useHub";
import { IconPlus, IconSearch, IconTasks } from "./Icons";
import { ActionButton, EmptyState, StatusBadge, TimeText } from "./Primitives";
import { ResizablePane } from "./ResizablePane";

export type TaskFilter = "all" | "active" | "attention" | "done";

function extractTaskTimestamp(
  task: Task,
  hub: Hub,
  observedChangeMap: Map<string, { version: number; updatedAt: string }>,
): string | null {
  const candidates: string[] = [];
  if (task.latest_requirement_change?.confirmed_at) {
    candidates.push(task.latest_requirement_change.confirmed_at);
  }
  const cancelAt = task.cancellation?.cancel_requested_at;
  if (typeof cancelAt === "string" && cancelAt) {
    candidates.push(cancelAt);
  }
  const approval = hub.inbox?.pending_approvals?.find(item => item.task_id === task.task_id);
  if (approval?.created_at) {
    candidates.push(approval.created_at);
  }
  const observed = observedChangeMap.get(task.task_id);
  if (observed?.updatedAt) {
    candidates.push(observed.updatedAt);
  }
  let bestIso: string | null = null;
  let bestMs = -Infinity;
  for (const iso of candidates) {
    const ms = Date.parse(iso);
    if (Number.isFinite(ms) && ms > bestMs) {
      bestMs = ms;
      bestIso = iso;
    }
  }
  return bestIso;
}

export function TaskListPane({
  hub,
  allCount,
  blockedCount,
  tasks,
  selectedId,
  search,
  filter,
  onSearch,
  onFilter,
  onSelect,
  onCreate,
}: {
  hub: Hub;
  allCount: number;
  blockedCount: number;
  tasks: Task[];
  selectedId?: string;
  search: string;
  filter: TaskFilter;
  onSearch: (val: string) => void;
  onFilter: (val: TaskFilter) => void;
  onSelect: (id: string) => void;
  onCreate: () => void;
}) {
  const versionSeenRef = useRef<Map<string, { version: number; updatedAt: string }>>(new Map());
  const rowRefs = useRef<Map<string, HTMLButtonElement>>(new Map());
  const projectKey = `${hub.generation ?? ""}\0${hub.snapshot?.project.project_id ?? ""}`;
  const lastProjectKeyRef = useRef(projectKey);

  if (lastProjectKeyRef.current !== projectKey) {
    lastProjectKeyRef.current = projectKey;
    versionSeenRef.current = new Map();
  }

  useEffect(() => {
    const nowIso = new Date().toISOString();
    const map = versionSeenRef.current;
    for (const task of tasks) {
      const prev = map.get(task.task_id);
      if (!prev) {
        map.set(task.task_id, { version: task.version, updatedAt: "" });
      } else if (prev.version !== task.version) {
        map.set(task.task_id, { version: task.version, updatedAt: nowIso });
      }
    }
  }, [tasks]);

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
            <span className="ch-list-count">{tasks.length}/{allCount}</span>
          </div>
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

        <div className="ch-search-box">
          <IconSearch size={13} />
          <input
            className="ch-search-input"
            aria-label="搜索任务"
            value={search}
            onChange={e => onSearch(e.target.value)}
            onKeyDown={handleSearchKeyDown}
            placeholder="搜索需求标题或编号…"
          />
        </div>

        <div className="ch-filter-chips" role="group" aria-label="按任务状态筛选">
          {([
            ["all", `全部 ${allCount}`],
            ["active", "自动推进中"],
            ["attention", `需处理 ${blockedCount}`],
            ["done", "已结束"],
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
          const updatedAt = extractTaskTimestamp(task, hub, versionSeenRef.current);
          const requiredItems = task.work_items.filter(item => item.required && !item.assignment?.transferred_to);
          const doneItems = requiredItems.filter(item => item.state === "submitted" || item.state === "accepted").length;
          const progressHint = task.state === "draft"
            ? "待启动"
            : requiredItems.length > 0
              ? `${doneItems}/${requiredItems.length} 项完成`
              : "";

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
                <span className="ch-row-title">{task.declaration.title}</span>
                <StatusBadge value={badgeVal} domain="task" label={stageLabel} />
              </div>
              <div className="ch-row-meta">
                <span className="ch-row-sub">
                  {task.collaboration_mode === "multi" ? "多 Agent" : "单开发"} · {shortenId(task.task_id, 10, 4)}
                </span>
                {updatedAt ? (
                  <TimeText value={updatedAt} relativeOnly />
                ) : progressHint ? (
                  <span className="ch-tabular">{progressHint}</span>
                ) : null}
              </div>
              {task.attention && (
                <div className="ch-row-meta" style={{ color: "var(--warn-fg)" }}>
                  <span className="ch-row-sub">{task.attention.summary}</span>
                </div>
              )}
            </button>
          );
        })}
        {tasks.length === 0 && (
          <EmptyState
            icon={<IconTasks size={18} />}
            title={allCount === 0 ? "还没有研发任务" : "没有匹配的任务"}
            description={allCount === 0 ? "点击上方「新建需求」，输入标题和目标即可自动开工。" : "试试切换筛选条件或清空搜索词。"}
          />
        )}
      </div>
    </ResizablePane>
  );
}
