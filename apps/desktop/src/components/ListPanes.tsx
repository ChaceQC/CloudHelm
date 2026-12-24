import { shortenId } from "../lib/format";
import { DELIVERY_KIND_LABELS, TASK_STAGE_LABELS } from "../lib/status";
import type { DeliverySummaryItem, Task } from "../types";
import type { Hub } from "../useHub";
import { IconPackage, IconPlan, IconPlus, IconSearch, IconTasks } from "./Icons";
import { ActionButton, EmptyState, StatusBadge } from "./Primitives";

export type TaskFilter = "all" | "active" | "attention" | "done";
export type PlanFilter = "all" | "pending" | "approved";
export type ObjectFilter = "all" | "release" | "configuration" | "environment";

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
  return (
    <section className="ch-list-pane" aria-label="任务列表">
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
        {tasks.map(task => {
          const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
          const stageLabel = TASK_STAGE_LABELS[stage] ?? stage;
          const badgeVal = stage === "needs_attention" ? "warn" : stage === "done" ? task.state : "running";
          return (
            <button
              type="button"
              key={task.task_id}
              className={`ch-list-row ${selectedId === task.task_id ? "selected" : ""}`}
              onClick={() => onSelect(task.task_id)}
            >
              <div className="ch-row-top">
                <span className="ch-row-title">{task.declaration.title}</span>
                <StatusBadge value={badgeVal} label={stageLabel} />
              </div>
              <div className="ch-row-meta">
                <span className="ch-row-sub">
                  {task.collaboration_mode === "multi" ? "多 Agent" : "单开发"} · {shortenId(task.task_id, 10, 4)}
                </span>
                <span className="ch-tabular">v{task.version}</span>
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
    </section>
  );
}

export function PlanListPane({
  hub,
  allCount,
  pendingCount,
  plans,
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
  pendingCount: number;
  plans: DeliverySummaryItem[];
  selectedId?: string;
  search: string;
  filter: PlanFilter;
  onSearch: (val: string) => void;
  onFilter: (val: PlanFilter) => void;
  onSelect: (id: string) => void;
  onCreate: () => void;
}) {
  return (
    <section className="ch-list-pane" aria-label="部署计划列表">
      <div className="ch-list-header">
        <div className="ch-list-title-row">
          <div style={{ display: "flex", alignItems: "baseline", gap: 6 }}>
            <h1 className="ch-list-title">部署批准</h1>
            <span className="ch-list-count">{plans.length}/{allCount}</span>
          </div>
          <ActionButton
            variant="primary"
            size="sm"
            disabled={!hub.can("project.manage")}
            disabledReason={hub.whyCannot("project.manage")}
            onClick={onCreate}
          >
            <IconPlus size={13} />
            <span>新建计划</span>
          </ActionButton>
        </div>
        <div className="ch-search-box">
          <IconSearch size={13} />
          <input
            className="ch-search-input"
            aria-label="搜索部署计划"
            value={search}
            onChange={e => onSearch(e.target.value)}
            placeholder="搜索目标或 Plan ID…"
          />
        </div>
        <div className="ch-filter-chips">
          {([
            ["all", `全部 ${allCount}`],
            ["pending", `待批准 ${pendingCount}`],
            ["approved", "已批准"],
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
        {plans.map(plan => (
          <button
            type="button"
            key={plan.object_id}
            className={`ch-list-row ${selectedId === plan.object_id ? "selected" : ""}`}
            onClick={() => onSelect(plan.object_id)}
          >
            <div className="ch-row-top">
              <span className="ch-row-title">{plan.target_id ?? "未指定目标"}</span>
              <StatusBadge value={plan.status ?? (plan.approved ? "awaiting_remote_agent" : "approval_pending")} />
            </div>
            <div className="ch-row-meta">
              <span className="ch-mono">{shortenId(plan.object_id, 12, 6)}</span>
              <span>r{plan.revision}</span>
            </div>
            {plan.operation_id && (
              <div className="ch-row-meta">
                <span className="ch-mono">Op: {shortenId(plan.operation_id, 10, 5)}</span>
              </div>
            )}
          </button>
        ))}
        {plans.length === 0 && (
          <EmptyState
            icon={<IconPlan size={18} />}
            title={allCount === 0 ? "暂无部署计划" : "无匹配部署计划"}
            description={allCount === 0 ? "请先在「交付对象」中准备好 Release、配置修订与环境，再点击上方「新建计划」发起审批。" : "尝试切换筛选条件或清空搜索词。"}
          />
        )}
      </div>
    </section>
  );
}

export function ObjectListPane({
  hub,
  allCount,
  objects,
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
  objects: DeliverySummaryItem[];
  selectedId?: string;
  search: string;
  filter: ObjectFilter;
  onSearch: (val: string) => void;
  onFilter: (val: ObjectFilter) => void;
  onSelect: (id: string) => void;
  onCreate: () => void;
}) {
  return (
    <section className="ch-list-pane" aria-label="交付对象列表">
      <div className="ch-list-header">
        <div className="ch-list-title-row">
          <div style={{ display: "flex", alignItems: "baseline", gap: 6 }}>
            <h1 className="ch-list-title">交付对象</h1>
            <span className="ch-list-count">{objects.length}/{allCount}</span>
          </div>
          <ActionButton
            variant="primary"
            size="sm"
            disabled={!hub.can("project.manage")}
            disabledReason={hub.whyCannot("project.manage")}
            onClick={onCreate}
          >
            <IconPlus size={13} />
            <span>新建对象</span>
          </ActionButton>
        </div>
        <div className="ch-search-box">
          <IconSearch size={13} />
          <input
            className="ch-search-input"
            aria-label="搜索交付对象"
            value={search}
            onChange={e => onSearch(e.target.value)}
            placeholder="搜索对象 ID 或目标…"
          />
        </div>
        <div className="ch-filter-chips">
          {([
            ["all", "全部"],
            ["release", "Release"],
            ["configuration", "配置修订"],
            ["environment", "环境"],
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
        {objects.map(obj => (
          <button
            type="button"
            key={obj.object_id}
            className={`ch-list-row ${selectedId === obj.object_id ? "selected" : ""}`}
            onClick={() => onSelect(obj.object_id)}
          >
            <div className="ch-row-top">
              <span className="ch-row-title">
                {obj.target_id ? `${obj.target_id}` : shortenId(obj.object_id, 14, 6)}
              </span>
              <span className="ch-code-tag">{DELIVERY_KIND_LABELS[obj.kind]}</span>
            </div>
            <div className="ch-row-meta">
              <span className="ch-mono">{shortenId(obj.object_id, 12, 6)}</span>
              <span className="ch-tabular">修订 r{obj.revision}</span>
            </div>
          </button>
        ))}
        {objects.length === 0 && (
          <EmptyState
            icon={<IconPackage size={18} />}
            title={allCount === 0 ? "暂无交付对象" : "无匹配交付对象"}
            description={allCount === 0 ? "点击上方「新建对象」依次创建 Release、配置修订与部署环境，随后即可发起部署计划。" : "尝试切换对象类型筛选或清空搜索词。"}
          />
        )}
      </div>
    </section>
  );
}
