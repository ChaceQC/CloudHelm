import type { AgentSummary } from "../../hub-contract.generated";
import { shortenId, workItemName } from "../../lib/format";
import { buildOperationJump, type AppNavigation, type TaskTab } from "../../lib/navigation";
import { statusInfo } from "../../lib/status";
import type { Task, WorkItem } from "../../types";
import type { Hub } from "../../useHub";
import { IconChevronDown } from "../Icons";
import { MergeTaskProgress } from "../MergeTaskProgress";
import { ActionButton, Callout, IdChip, JsonDrawer, KeyValueGrid, StatusBadge } from "../Primitives";
import { TaskResources } from "../TaskResources";
import { describeBlocker } from "./taskBlockers";

export function TaskMergeResourcesTab({
  hub,
  task,
  nav,
  isExpert,
  toggleMode,
  workspaceItems,
  reconciling,
  reconcileLock,
  onReconcile,
  onJumpTab,
  onOpenTakeover,
  onAcceptItem,
}: {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  isExpert: boolean;
  toggleMode: () => void;
  workspaceItems: NonNullable<AgentSummary["work_items"]>;
  reconciling: boolean;
  reconcileLock: string;
  onReconcile: () => void;
  onJumpTab: (next: TaskTab) => void;
  onOpenTakeover: (workItemId?: string) => void;
  onAcceptItem: (item: WorkItem) => void;
}) {
  const reconcileActionPerm = task.cancellation ? "task.cancel" : "task.command";

  const expertDetailsBody = (
    <>
      <KeyValueGrid
        items={[
          { label: "任务业务版本", value: `v${task.version}` },
          { label: "控制修订", value: `r${task.control_revision}` },
          { label: "输入有效性修订", value: `r${task.input_validity_revision}` },
          { label: "当前输入状态", value: <StatusBadge value={task.input_status} label={statusInfo(task.input_status).label} /> },
        ]}
      />
      {workspaceItems.length > 0 && (
        <div className="ch-stack-xs">
          <span className="ch-field-label">工作区修订与控制 ({workspaceItems.length})</span>
          {workspaceItems.map(item => {
            const work = task.work_items.find(w => w.work_item_id === item.work_item_id);
            const label = work?.assignment ? workItemName(work.assignment.key) : shortenId(item.work_item_id, 6, 4);
            return (
              <div key={item.work_item_id} className="ch-card-subtle ch-row-between ch-row-wrap">
                <div className="ch-row ch-row-wrap">
                  <strong>{label}</strong>
                  {item.workspace_id && <IdChip value={item.workspace_id} label="工作区" />}
                  {item.handoff_state && <StatusBadge value={item.handoff_state} />}
                </div>
                <button type="button" className="ch-btn ch-btn-sm" onClick={() => onOpenTakeover(item.work_item_id)}>
                  打开工作区控制
                </button>
              </div>
            );
          })}
        </div>
      )}
      {hub.availableActions.includes("resource.read") && (
        <TaskResources hub={hub} taskId={task.task_id} />
      )}
      {!isExpert && (
        <div className="ch-btn-group">
          <ActionButton
            size="sm"
            disabled={reconciling || !hub.can(reconcileActionPerm, reconcileLock)}
            disabledReason={reconciling ? "正在核对后台状态…" : hub.whyCannot(reconcileActionPerm, reconcileLock)}
            onClick={onReconcile}
          >
            {reconciling ? "核对中…" : "核对后台状态"}
          </ActionButton>
        </div>
      )}
      <JsonDrawer value={task} title="查看任务原始 JSON" />
    </>
  );

  return (
    <div className="ch-form-stack">
      {task.state !== "draft" ? (
        <MergeTaskProgress hub={hub} task={task} nav={nav} onAccept={onAcceptItem} />
      ) : (
        <Callout tone="info">任务启动并提交候选代码后，这里会显示合并队列进度。</Callout>
      )}

      {task.blockers.length > 0 && (
        <div className="ch-blocker-list">
          <strong className="ch-task-blocker-heading">当前待满足条件 ({task.blockers.length})</strong>
          {task.blockers.map((blocker, idx) => {
            const info = describeBlocker(blocker);
            const targetId = blocker.object_id ?? task.task_id;
            const isOp = blocker.object_kind === "operation" && !!blocker.object_id;
            const isMerge = (isOp || blocker.object_kind === "merge_queue") && !!blocker.object_id?.startsWith("merge-entry-");
            const runBlockerAction = () => {
              if (isMerge && blocker.object_id) {
                nav.openMergeQueue(blocker.object_id, task.task_id);
              } else if (info.target === "merge_queue") {
                nav.openMergeQueue(undefined, task.task_id);
              } else if (info.target === "verification") {
                onJumpTab("verification");
              } else if (info.target === "human_test") {
                onJumpTab("human_test");
              } else if (info.target === "agent") {
                onJumpTab("agent");
              } else if (info.target === "operation") {
                if (isOp && blocker.object_id) {
                  nav.openOperation(buildOperationJump(blocker.object_id, { taskId: task.task_id }));
                } else {
                  nav.openOperation();
                }
              }
            };
            return (
              <div className="ch-blocker-card" key={`${blocker.code}-${targetId}-${idx}`}>
                <div className="ch-stack-xs ch-flex-1">
                  <div className="ch-row ch-row-wrap">
                    <strong className="ch-task-blocker-title">{info.title}</strong>
                    {isExpert && <span className="ch-code-tag">{blocker.code}</span>}
                  </div>
                  <span className="ch-muted">{info.hint}</span>
                </div>
                <div className="ch-btn-group ch-flex-none">
                  {(info.actionLabel || isMerge) && (
                    <button type="button" className="ch-btn ch-btn-sm" onClick={runBlockerAction}>
                      {info.actionLabel ?? "前往合并队列"}
                    </button>
                  )}
                  {isExpert && (
                    <IdChip
                      value={targetId}
                      onClick={isMerge
                        ? () => nav.openMergeQueue(blocker.object_id!, task.task_id)
                        : isOp
                          ? () => nav.openOperation(buildOperationJump(blocker.object_id!, { taskId: task.task_id }))
                          : undefined}
                    />
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      <div className="ch-btn-group">
        <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => nav.openMergeQueue(undefined, task.task_id)}>
          打开合并队列
        </button>
        {isExpert && (
          <ActionButton
            size="sm"
            disabled={reconciling || !hub.can(reconcileActionPerm, reconcileLock)}
            disabledReason={reconciling ? "正在核对后台状态…" : hub.whyCannot(reconcileActionPerm, reconcileLock)}
            onClick={onReconcile}
          >
            {reconciling ? "核对中…" : "核对后台状态"}
          </ActionButton>
        )}
      </div>

      {isExpert ? (
        <div className="ch-expert-section">
          <div className="ch-expert-section-head">
            <span>专家详情：资源占用、工作区修订与原始数据</span>
          </div>
          <div className="ch-expert-section-body">{expertDetailsBody}</div>
        </div>
      ) : (
        <>
          <div className="ch-expert-banner">
            <span>底层工作区修订控制、Runner 资源占用与原始 JSON 已收纳，可在下方按需展开或切到专家模式默认查看。</span>
            <button type="button" className="ch-btn ch-btn-sm" onClick={toggleMode}>
              切到专家模式
            </button>
          </div>
          <details className="ch-expert-section">
            <summary>
              <span>专家详情（资源占用、工作区修订与底层控制）</span>
              <IconChevronDown size={14} />
            </summary>
            <div className="ch-expert-section-body">{expertDetailsBody}</div>
          </details>
        </>
      )}
    </div>
  );
}
