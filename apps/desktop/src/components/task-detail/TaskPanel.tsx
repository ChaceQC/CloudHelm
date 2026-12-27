import { AgentPanel } from "../../AgentPanel";
import { HumanTestPanel } from "../../HumanTestPanel";
import type { AppNavigation, TaskDiffIntent, TaskTab, VerificationJumpTarget } from "../../lib/navigation";
import type { useCommandAction } from "../../lib/useCommandAction";
import { useUxMode } from "../../lib/uxMode";
import "../../styles/task-agent.css";
import type { Hub } from "../../useHub";
import { VerificationPanel } from "../../VerificationPanel";
import { IconTasks } from "../Icons";
import { EmptyState, ErrorNotice, SegmentedControl } from "../Primitives";
import { TaskAutoSummary } from "../TaskAutoSummary";
import { TaskDetailHeader } from "./TaskDetailHeader";
import { TaskMergeResourcesTab } from "./TaskMergeResourcesTab";
import { TaskModals } from "./TaskModals";
import { useTaskPanel } from "./useTaskPanel";
import "./task-detail.css";

export function TaskPanel({
  hub,
  taskId,
  tabIntent,
  diffIntent,
  verificationIntent,
  nav,
  onTaskDeleted,
}: {
  hub: Hub;
  taskId?: string;
  tabIntent?: { tab: TaskTab; nonce: number } | null;
  diffIntent?: TaskDiffIntent | null;
  verificationIntent?: VerificationJumpTarget | null;
  nav: AppNavigation;
  onTaskDeleted?: (deletedTaskId: string) => void;
}) {
  const { isExpert, toggleMode } = useUxMode();
  const state = useTaskPanel({ hub, taskId, tabIntent, nav, onTaskDeleted });
  const { task, taskQuery, agent, progress } = state;

  if (!taskId || state.isDeleted) {
    return (
      <div className="ch-detail-pane">
        <EmptyState
          icon={<IconTasks size={20} />}
          title="选择一条需求查看进度"
          description="从左侧选择任务，或点「新建需求」提交目标，后台会自动推进开发、验收和合入。"
        />
      </div>
    );
  }

  if (!task || !state.version) {
    return (
      <div className="ch-detail-pane">
        <div className="ch-detail-scroll">
          {taskQuery.error ? (
            <ErrorNotice
              code={taskQuery.error}
              prefix="读取任务详情失败"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={taskQuery.reload}>重试</button>}
            />
          ) : (
            <EmptyState icon={<IconTasks size={20} />} title="正在加载任务详情…" />
          )}
        </div>
      </div>
    );
  }

  const needsHumanTest = task.attention?.kind === "human_test";
  const hasRunningAgent = !!agent?.sessions.some(s =>
    s.runs.some(r => r.state === "running" || r.state === "queued"),
  );
  const activeWorkspaceItem = state.workspaceItems.find(item => item.work_item_id === state.takeoverWorkItemId)
    ?? state.workspaceItems[0]
    ?? null;
  const hasHumanOwnedHandoff = state.workspaceItems.some(
    item => item.handoff_state && item.handoff_state !== "agent_owned",
  );

  const diffDisabledReason = !state.canReadDiff
    ? "没有读取工作区差异的权限"
    : state.materializedItems.length === 0
      ? "等待工作区代码准备就绪后可查看改动"
      : undefined;
  const takeoverDisabledReason = task.state === "draft"
    ? "启动任务并准备工作区后可人工接管"
    : state.workspaceItems.length === 0
      ? "开发会话准备好工作区后可人工接管"
      : undefined;

  const renderPendingRetry = (action: ReturnType<typeof useCommandAction>) => {
    const pending = action.pendingConflict
      ? hub.pending.find(item => item.idempotency_key === action.pendingConflict!.idempotency_key) ?? null
      : null;
    if (!pending) return undefined;
    const retryBusy = hub.isBusy(`retry:${pending.idempotency_key}`);
    return (
      <button
        type="button"
        className="ch-btn ch-btn-sm"
        disabled={retryBusy}
        onClick={() => {
          void hub.retry(pending).then(outcome => {
            if (outcome.ok) action.clearError();
            else if (outcome.error) action.setError(outcome.error);
          });
        }}
      >
        {retryBusy ? "核对中…" : "核对结果"}
      </button>
    );
  };

  return (
    <article className="ch-detail-pane">
      <TaskDetailHeader
        hub={hub}
        task={task}
        nav={nav}
        isExpert={isExpert}
        activeTab={state.activeTab}
        setActiveTab={state.setActiveTab}
        setTestSubTab={state.setTestSubTab}
        needsHumanTest={needsHumanTest}
        hasRunningAgent={hasRunningAgent}
        hasHumanOwnedHandoff={hasHumanOwnedHandoff}
        diffDisabledReason={diffDisabledReason}
        takeoverDisabledReason={takeoverDisabledReason}
        startLock={state.startLock}
        toggleLock={state.toggleLock}
        cancelLock={state.cancelLock}
        deleteLock={state.deleteLock}
        starting={state.starting}
        toggling={state.toggling}
        cancelling={state.cancelling}
        deleting={state.deleting}
        menuOpen={state.menuOpen}
        setMenuOpen={state.setMenuOpen}
        menuRef={state.menuRef}
        onOpenDiff={() => state.openDiffDrawer()}
        onOpenTakeover={() => state.openTakeoverModal()}
        onStart={state.startTask}
        onPauseOrResume={state.pauseOrResume}
        onReload={() => { taskQuery.reload(); void hub.refresh(); }}
        onOpenCancel={() => {
          state.cancelAction.clearError();
          state.setCancelReason("");
          state.setConfirmCancel(true);
        }}
        onOpenDelete={() => {
          state.deleteAction.clearError();
          state.setConfirmDelete(true);
        }}
      />

      <div className="ch-detail-scroll">
        {taskQuery.refreshError && (
          <ErrorNotice
            code={taskQuery.refreshError}
            prefix="任务详情刷新失败，当前显示上次数据"
            tone="warn"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={taskQuery.reload}>重试</button>}
          />
        )}
        {state.taskAction.error && (
          <ErrorNotice
            code={state.taskAction.error}
            prefix="任务操作未完成"
            action={renderPendingRetry(state.taskAction)}
          />
        )}

        {state.activeTab === "overview" && (
          <TaskAutoSummary
            hub={hub}
            task={task}
            agent={agent}
            diffIntent={diffIntent}
            nav={nav}
            onSwitchTab={state.jumpTab}
            onResume={state.pauseOrResume}
            onOpenTakeover={() => state.openTakeoverModal()}
            onOpenDiff={state.openDiffDrawer}
            canOpenDiff={!diffDisabledReason}
          />
        )}

        {state.activeTab === "agent" && (
          <AgentPanel
            hub={hub}
            task={task}
            nav={nav}
            progress={progress}
            onOpenTakeover={state.openTakeoverModal}
          />
        )}

        {state.activeTab === "verification" && (
          <div className="ch-form-stack">
            <div className="ch-section-head ch-row-wrap">
              <SegmentedControl
                value={state.testSubTab}
                onChange={state.setTestSubTab}
                ariaLabel="验收与测试分类"
                options={[
                  { value: "formal", label: "自动验收" },
                  { value: "human", label: needsHumanTest ? "人工测试（待处理）" : "人工测试" },
                ]}
              />
            </div>

            {state.testSubTab === "formal" ? (
              <VerificationPanel hub={hub} task={task} jumpTarget={verificationIntent} nav={nav} />
            ) : (
              <HumanTestPanel hub={hub} task={task} nav={nav} />
            )}
          </div>
        )}

        {state.activeTab === "merge_resources" && (
          <TaskMergeResourcesTab
            hub={hub}
            task={task}
            nav={nav}
            isExpert={isExpert}
            toggleMode={toggleMode}
            workspaceItems={state.workspaceItems}
            reconciling={state.reconciling}
            reconcileLock={state.reconcileLock}
            onReconcile={state.reconcileTask}
            onJumpTab={state.jumpTab}
            onOpenTakeover={state.openTakeoverModal}
            onAcceptItem={state.setAcceptingItem}
          />
        )}
      </div>

      <TaskModals
        hub={hub}
        task={task}
        nav={nav}
        version={state.version}
        workspaceItems={state.workspaceItems}
        activeWorkspaceItem={activeWorkspaceItem}
        takeoverOpen={state.takeoverOpen}
        onCloseTakeover={() => state.setTakeoverOpen(false)}
        onSelectWorkspaceItem={state.setTakeoverWorkItemId}
        onRefreshProgress={() => progress.summary.load(progress.summaryRoute)}
        confirmCancel={state.confirmCancel}
        cancelling={state.cancelling}
        cancelReason={state.cancelReason}
        setCancelReason={state.setCancelReason}
        cancelError={state.cancelAction.error}
        cancelRetryAction={renderPendingRetry(state.cancelAction)}
        onCloseCancel={() => {
          if (!state.cancelling) {
            state.cancelAction.clearError();
            state.setConfirmCancel(false);
          }
        }}
        onConfirmCancel={state.submitCancel}
        confirmDelete={state.confirmDelete}
        deleting={state.deleting}
        deleteError={state.deleteAction.error}
        deleteRetryAction={renderPendingRetry(state.deleteAction)}
        onCloseDelete={() => {
          if (!state.deleting) {
            state.deleteAction.clearError();
            state.setConfirmDelete(false);
          }
        }}
        onConfirmDelete={state.submitDelete}
        acceptingItem={state.acceptingItem}
        onCloseAcceptingItem={() => state.setAcceptingItem(null)}
      />
    </article>
  );
}
