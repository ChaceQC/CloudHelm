import { useEffect, useMemo, useState } from "react";
import { taskPath } from "../api";
import { amountPattern, type IncidentProps, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import { useScopedQuery } from "../lib/useScopedQuery";
import type { Task } from "../types";
import { ActionButton, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

interface PriorityOverview {
  approval: {
    task_id?: string;
    approved_by: string;
    approved_at: string;
    expires_at: string;
    reason: string;
  } | null;
  active: boolean;
  last_decision: "emergency" | "normal_after_limit" | null;
  queue_head_task_id: string | null;
  queue_head_state: string | null;
  waiting_for_review: boolean;
  occupants: {
    pool_id: string;
    task_id: string | null;
    operation_id: string | null;
    state: string;
    expires_at: string;
    option: "request_stop" | "wait" | "reconcile";
  }[];
}

const allocationStates: Record<string, string> = {
  reserved: "已预留",
  active: "使用中",
  releasing: "释放中",
  orphaned: "等待核对",
};

const budgetStates = {
  pending: "待审批",
  approved: "已批准",
  rejected: "已拒绝",
  expired: "已过期",
};

interface Budget {
  budget_id: string;
  task_id?: string;
  status: keyof typeof budgetStates;
  amount: string;
  currency: string;
  requested_by: string;
  created_at: string;
  expires_at: string;
  reason: string;
  decided_by: string | null;
  decided_at: string | null;
  effective_budget_cost: string;
  remaining_budget: string;
  unknown_request_count: number;
  unknown_reserved_cost: string;
  known_calculated_cost: string | null;
  known_billed_cost: string | null;
}

interface BudgetList {
  items: Budget[];
  can_request: boolean;
  can_approve: boolean;
}

export interface IncidentResourcesProps extends IncidentProps {
  repairTaskIds: string[];
  defaultTaskId?: string | null;
  canApprove: boolean;
}

export function IncidentResources(props: IncidentResourcesProps) {
  const { hub, nav, route, incident, reload, repairTaskIds, defaultTaskId, canApprove } = props;
  const uniqueTaskIds = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    for (const id of [defaultTaskId, ...repairTaskIds]) {
      if (id && !seen.has(id)) {
        seen.add(id);
        out.push(id);
      }
    }
    return out;
  }, [defaultTaskId, repairTaskIds]);

  const [selectedTaskId, setSelectedTaskId] = useState<string | null>(() => uniqueTaskIds[0] ?? null);

  useEffect(() => {
    setSelectedTaskId(prev => (prev && uniqueTaskIds.includes(prev) ? prev : (uniqueTaskIds[0] ?? null)));
  }, [uniqueTaskIds]);

  const priorityRoute = selectedTaskId
    ? `${route}/priority?task_id=${encodeURIComponent(selectedTaskId)}`
    : `${route}/priority`;
  const { data, error, reload: reloadPriority } = useIncidentQuery<PriorityOverview>(hub, priorityRoute, reload);
  const taskDetailQuery = useScopedQuery<Task>({
    hub,
    route: selectedTaskId ? taskPath(selectedTaskId) : undefined,
    enabled: Boolean(selectedTaskId && hub.availableActions.includes("resource.read")),
    resetKey: `${hub.generation ?? ""}\0incident-res-task\0${selectedTaskId ?? ""}`,
    deps: [hub.domainRevs.tasks, reload],
  });
  const task = taskDetailQuery.data;
  const active = (incident.status === "investigating" || incident.status === "observing")
    && !!task && !task.ordinary_progress_closed;

  return (
    <>
      {uniqueTaskIds.length > 1 && (
        <section className="ch-card">
          <label className="ch-field">
            <span className="ch-field-label">当前目标修复任务（共 {uniqueTaskIds.length} 条）</span>
            <select
              className="ch-select ch-input-mono"
              value={selectedTaskId ?? ""}
              onChange={e => setSelectedTaskId(e.target.value || null)}
            >
              {uniqueTaskIds.map((id, idx) => (
                <option key={id} value={id}>
                  #{idx + 1} · {id}{task?.task_id === id ? ` · ${task.title || task.declaration.title}` : ""}
                </option>
              ))}
            </select>
            <span className="ch-field-hint">切换修复任务后，下方的优先排队状态和应急预算操作会同步对应到所选任务。</span>
          </label>
        </section>
      )}

      <section className="ch-card">
        <div className="ch-events-toolbar">
          <h3 className="ch-section-title">项目队首与共享主机</h3>
          {selectedTaskId && (
            <IdChip label="目标任务" value={selectedTaskId} onClick={() => nav.openTask(selectedTaskId)} />
          )}
        </div>
        {error ? (
          <ErrorNotice
            code={error}
            prefix="查询排队情况失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadPriority}>重试</button>}
          />
        ) : !data ? (
          <p className="ch-muted">正在查询排队情况…</p>
        ) : (
          <>
            <QueueOverview data={data} nav={nav} />
            {data.approval && (
              <div className="ch-section">
                <h4 className="ch-section-title">紧急排序 · {data.active ? "生效中" : "已失效"}</h4>
                <div>{data.approval.approved_by} 于 <TimeText value={data.approval.approved_at} /> 批准 · {data.approval.reason}</div>
                <div>有效期至 <TimeText value={data.approval.expires_at} mode={data.active ? "countdown" : "auto"} /></div>
                <div>
                  上次入队 · {data.last_decision === "emergency"
                    ? "优先排队"
                    : data.last_decision === "normal_after_limit"
                      ? "已达到连续优先次数上限，按普通顺序排队"
                      : "暂无记录"}
                </div>
              </div>
            )}
            {active && canApprove && !data.active && selectedTaskId && (
              <form
                className="ch-form-stack"
                onSubmit={event => {
                  event.preventDefault();
                  const form = new FormData(event.currentTarget);
                  void hub.command(route + "/priority", {
                    task_id: selectedTaskId,
                    minutes: Number(form.get("minutes")),
                    reason: form.get("reason"),
                  });
                }}
              >
                <div className="ch-form-row">
                  <label className="ch-field">
                    <span className="ch-field-label">优先排队时长（1 至 30 分钟）</span>
                    <input className="ch-input" name="minutes" type="number" required min={1} max={30} />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">批准理由</span>
                    <input className="ch-input" name="reason" maxLength={320} required />
                  </label>
                </div>
                <div className="ch-btn-group">
                  <ActionButton variant="primary" type="submit" disabled={!hub.writable} disabledReason={hub.whyCannot()}>
                    批准修复任务优先排队
                  </ActionButton>
                  <IdChip value={selectedTaskId} />
                </div>
              </form>
            )}
          </>
        )}
      </section>

      {selectedTaskId ? (
        <EmergencyBudgets
          {...props}
          task={task}
          selectedTaskId={selectedTaskId}
          hasMultipleTasks={uniqueTaskIds.length > 1}
          active={active}
        />
      ) : (
        <p className="ch-muted">创建修复任务后可单独审批紧急排序和应急预算。</p>
      )}
    </>
  );
}

function QueueOverview({ data, nav }: { data: PriorityOverview; nav: AppNavigation }) {
  const { queue_head_task_id, queue_head_state, occupants, waiting_for_review } = data;
  return (
    <>
      {queue_head_task_id ? (
        <div className="ch-btn-group">
          项目队首 <IdChip value={queue_head_task_id} onClick={() => nav.openMergeQueue(undefined, queue_head_task_id)} />
          {queue_head_state && <StatusBadge value={queue_head_state} label={waiting_for_review ? "等待审查" : undefined} />}
        </div>
      ) : (
        <span className="ch-muted">项目暂无排队中的合并任务</span>
      )}
      {!occupants.length ? (
        <span className="ch-muted">当前没有构建等高负载任务占用主机</span>
      ) : (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead><tr><th>资源池</th><th>占用任务与操作</th><th>占用状态</th><th>到期时间</th><th>处理方式</th></tr></thead>
            <tbody>
              {occupants.map(({ task_id, operation_id, pool_id, expires_at, state, option }, index) => (
                <tr key={operation_id ?? index}>
                  <td><IdChip value={pool_id} /></td>
                  <td>
                    {task_id ? (
                      <>
                        <IdChip value={task_id} onClick={() => nav.openTask(task_id)} />
                        <br /><IdChip value={operation_id} />
                      </>
                    ) : "其他项目"}
                  </td>
                  <td>{allocationStates[state] ?? state}</td>
                  <td><TimeText value={expires_at} mode="countdown" /></td>
                  <td>
                    {option === "request_stop" && task_id ? (
                      <ActionButton size="sm" onClick={() => nav.openTask(task_id, "overview")}>
                        前往任务申请取消
                      </ActionButton>
                    ) : option === "reconcile" ? "等待核对释放情况" : "等待执行结束"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </>
  );
}

function EmergencyBudgets({
  hub,
  nav,
  route,
  reload,
  task,
  selectedTaskId,
  hasMultipleTasks,
  active,
}: IncidentProps & { task?: Task; selectedTaskId: string; hasMultipleTasks: boolean; active: boolean }) {
  const path = route + "/budgets";
  const [showAllTasks, setShowAllTasks] = useState(false);
  const { data, error, reload: reloadBudgets } = useIncidentQuery<BudgetList>(hub, path, reload);
  if (error) {
    return (
      <ErrorNotice
        code={error}
        prefix="查询应急预算失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadBudgets}>重试</button>}
      />
    );
  }
  if (!data) return <p className="ch-muted">正在查询应急预算…</p>;

  const visibleItems = hasMultipleTasks && !showAllTasks
    ? data.items.filter(item => !item.task_id || item.task_id === selectedTaskId)
    : data.items;

  return (
    <section className="ch-card">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">修复任务的应急预算</h3>
        {hasMultipleTasks && data.items.length > 0 && (
          <label className="ch-check" style={{ fontSize: 12, marginLeft: "auto" }}>
            <input
              type="checkbox"
              checked={showAllTasks}
              onChange={e => setShowAllTasks(e.target.checked)}
            />
            <span>显示全部修复任务的预算（{data.items.length}）</span>
          </label>
        )}
      </div>
      {task && (
        <div className="ch-btn-group">
          <IdChip value={task.task_id} onClick={() => nav.openTask(task.task_id)} />
          <span>普通预算上限 {task.declaration.budget.amount} {task.declaration.budget.currency}</span>
        </div>
      )}
      <p className="ch-muted">常规预算不足时，自动使用已批准的应急预算。</p>
      {task && active && data.can_request && (
        <form
          className="ch-form-stack"
          onSubmit={async event => {
            event.preventDefault();
            const form = event.currentTarget;
            const fields = new FormData(form);
            const outcome = await hub.command(path, {
              task_id: task.task_id,
              amount: fields.get("amount"),
              currency: task.declaration.budget.currency,
              expires_at: new Date(String(fields.get("until"))).toISOString(),
              reason: fields.get("reason"),
            });
            if (outcome.ok) form.reset();
          }}
        >
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">申请金额（{task.declaration.budget.currency}）</span>
              <input
                className="ch-input"
                name="amount"
                required
                inputMode="decimal"
                maxLength={25}
                pattern={"(?=.*[1-9])" + amountPattern}
                title="金额须大于零，整数部分最多 16 位，小数部分最多 8 位"
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">截止时间（本地）</span>
              <input className="ch-input" name="until" type="datetime-local" required />
            </label>
          </div>
          <label className="ch-field">
            <span className="ch-field-label">申请理由</span>
            <input className="ch-input" name="reason" required maxLength={512} />
          </label>
          <div className="ch-btn-group">
            <ActionButton type="submit" disabled={!hub.writable} disabledReason={hub.whyCannot()}>
              申请应急预算
            </ActionButton>
          </div>
        </form>
      )}
      {!visibleItems.length && (
        <span className="ch-muted">
          {hasMultipleTasks && !showAllTasks && data.items.length > 0
            ? "当前选中的修复任务暂无应急预算申请，可勾选右上角查看全部任务记录。"
            : "暂无应急预算申请"}
        </span>
      )}
      {visibleItems.map(item => (
        <BudgetRecord
          key={item.budget_id}
          item={item}
          hub={hub}
          nav={nav}
          route={path + "/" + encodeURIComponent(item.budget_id) + "/decision"}
          canApprove={active && data.can_approve}
        />
      ))}
    </section>
  );
}

function BudgetRecord({
  hub,
  nav,
  route,
  item,
  canApprove,
}: Pick<IncidentProps, "hub" | "nav" | "route"> & { item: Budget; canApprove: boolean }) {
  const pending = item.status === "pending";
  return (
    <div className="ch-section">
      <div className="ch-events-toolbar">
        <strong>{item.amount} {item.currency} · <IdChip value={item.budget_id} /></strong>
        {item.task_id && <IdChip label="任务" value={item.task_id} onClick={() => nav.openTask(item.task_id!)} />}
        <StatusBadge value={item.status} label={budgetStates[item.status]} />
      </div>
      <div>{item.requested_by} 于 <TimeText value={item.created_at} /> 申请 · {item.reason}</div>
      <div>有效期至 <TimeText value={item.expires_at} mode={pending || item.status === "approved" ? "countdown" : "auto"} /></div>
      {item.decided_by && <div>审批人 {item.decided_by} · <TimeText value={item.decided_at} /></div>}
      {(item.status === "approved" || item.status === "expired") && (
        <KeyValueGrid items={[
          { label: "已占额度", value: item.effective_budget_cost },
          { label: "剩余额度", value: item.remaining_budget },
          { label: "已知计算费用", value: item.known_calculated_cost ?? "暂无数据" },
          { label: "已知账单金额", value: item.known_billed_cost ?? "暂无数据" },
          { label: "待核对请求", value: item.unknown_request_count + " 笔" },
          { label: "待核对请求预留金额", value: item.unknown_reserved_cost },
        ]} />
      )}
      {pending && canApprove && (
        <div className="ch-btn-group">
          <ActionButton
            disabled={!hub.writable}
            disabledReason={hub.whyCannot()}
            variant="primary"
            onClick={() => hub.command(route, { decision: "approved" })}
          >
            批准 {item.amount} {item.currency}
          </ActionButton>
          <ActionButton
            disabled={!hub.writable}
            disabledReason={hub.whyCannot()}
            onClick={() => hub.command(route, { decision: "rejected" })}
          >
            拒绝申请
          </ActionButton>
        </div>
      )}
    </div>
  );
}
