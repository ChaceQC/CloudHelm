import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AgentPanel, useAgentProgress } from "./AgentPanel";
import { taskPath } from "./api";
import { ConfirmDialog } from "./components/ConfirmDialog";
import {
  IconClose, IconCode, IconFolder, IconMore, IconPlay, IconRefresh, IconTasks, IconTrash,
} from "./components/Icons";
import { MergeTaskProgress } from "./components/MergeTaskProgress";
import { ModalShell } from "./components/ModalShell";
import {
  ActionButton, Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, SegmentedControl, StatusBadge,
} from "./components/Primitives";
import { TaskAutoSummary } from "./components/TaskAutoSummary";
import { TaskResources } from "./components/TaskResources";
import { WorkItemAcceptModal } from "./components/WorkItemAcceptModal";
import { WorkspaceControlDrawer } from "./components/WorkspaceControlDrawer";
import { HumanTestPanel } from "./HumanTestPanel";
import { shortenId, workItemName } from "./lib/format";
import type { AppNavigation, TaskDiffIntent, TaskTab, VerificationJumpTarget } from "./lib/navigation";
import { buildOperationJump } from "./lib/navigation";
import { explainCode, TASK_STAGE_LABELS } from "./lib/status";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import "./styles/task-agent.css";
import type { Task, WorkItem } from "./types";
import type { Hub } from "./useHub";
import { VerificationPanel } from "./VerificationPanel";

export type { TaskTab };

type MainTab = "overview" | "agent" | "verification" | "merge_resources";
type TestSubTab = "auto" | "human";

function resolveMainTab(tab?: TaskTab): MainTab {
  if (!tab || tab === "overview") return "overview";
  if (tab === "human_test") return "verification";
  return tab;
}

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
  const [activeTab, setActiveTab] = useState<MainTab>(() => resolveMainTab(tabIntent?.tab));
  const [testSubTab, setTestSubTab] = useState<TestSubTab>(() =>
    tabIntent?.tab === "human_test" ? "human" : "auto",
  );
  const [menuOpen, setMenuOpen] = useState(false);
  const [takeoverOpen, setTakeoverOpen] = useState(false);
  const [takeoverWorkItemId, setTakeoverWorkItemId] = useState<string | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  const deletedTasks = hub.deletedIdsOf("task");
  const isDeleted = Boolean(taskId && deletedTasks.has(taskId));

  useEffect(() => {
    if (taskId && isDeleted) {
      onTaskDeleted?.(taskId);
    }
  }, [taskId, isDeleted, onTaskDeleted]);

  const taskQuery = useScopedQuery<Task>({
    hub,
    route: taskId && !isDeleted ? taskPath(taskId) : undefined,
    enabled: Boolean(taskId && !isDeleted && hub.availableActions.includes("resource.read")),
    resetKey: `${hub.generation ?? ""}\0task-detail\0${taskId ?? ""}`,
    deps: [hub.domainRevs.tasks],
  });
  const task = !isDeleted ? taskQuery.data : undefined;

  const progress = useAgentProgress(hub, task, !!task && task.state !== "draft");
  const agent = progress.canQuery ? progress.summary.current?.value : undefined;

  const [cancelReason, setCancelReason] = useState("");
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [acceptingItem, setAcceptingItem] = useState<WorkItem | null>(null);

  const taskAction = useCommandAction(hub);
  const cancelAction = useCommandAction(hub);
  const deleteAction = useCommandAction(hub);

  useEffect(() => {
    taskAction.clearError();
    cancelAction.clearError();
    deleteAction.clearError();
    setConfirmCancel(false);
    setConfirmDelete(false);
    setCancelReason("");
    setTakeoverOpen(false);
    setTakeoverWorkItemId(null);
  }, [task?.task_id, taskAction.clearError, cancelAction.clearError, deleteAction.clearError]);

  useEffect(() => {
    if (!tabIntent) return;
    setActiveTab(resolveMainTab(tabIntent.tab));
    if (tabIntent.tab === "human_test") setTestSubTab("human");
    else if (tabIntent.tab === "verification") setTestSubTab("auto");
  }, [tabIntent?.nonce]);

  useEffect(() => {
    if (!menuOpen) return;
    const onPointer = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenuOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenuOpen(false);
    };
    window.addEventListener("mousedown", onPointer);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", onPointer);
      window.removeEventListener("keydown", onKey);
    };
  }, [menuOpen]);

  const materializedItems = useMemo(
    () => (agent?.work_items ?? []).filter(item => !!item.materialization_operation_id),
    [agent],
  );
  const workspaceItems = useMemo(
    () => (agent?.work_items ?? []).filter(item => !!item.workspace_id),
    [agent],
  );

  const primaryWorkItemId = useMemo(() => {
    if (!task) return undefined;
    const integration = task.work_items.find(item => item.assignment?.key === "integration");
    const integrationMat = integration
      ? materializedItems.find(item => item.work_item_id === integration.work_item_id)
      : undefined;
    return integrationMat?.work_item_id
      ?? materializedItems[0]?.work_item_id
      ?? workspaceItems[0]?.work_item_id
      ?? task.work_items[0]?.work_item_id;
  }, [task, materializedItems, workspaceItems]);

  const canReadDiff = hub.availableActions.includes("resource.read")
    && hub.availableActions.includes("operation.query");

  const openDiffDrawer = useCallback((overrideWorkItemId?: string) => {
    if (!task) return;
    const targetWorkItemId = overrideWorkItemId ?? primaryWorkItemId;
    if (!targetWorkItemId || !canReadDiff) return;
    nav.openDrawer({
      kind: "diff",
      taskId: task.task_id,
      workItemId: targetWorkItemId,
      title: `${task.declaration.title} · 代码改动`,
    });
  }, [task, primaryWorkItemId, canReadDiff, nav]);

  const openTakeoverModal = useCallback((workItemId?: string) => {
    if (workItemId) {
      setTakeoverWorkItemId(workItemId);
    } else if (workspaceItems.length > 0 && !workspaceItems.some(item => item.work_item_id === takeoverWorkItemId)) {
      const humanOwned = workspaceItems.find(item => item.handoff_state && item.handoff_state !== "agent_owned");
      setTakeoverWorkItemId((humanOwned ?? workspaceItems[0]).work_item_id);
    }
    setTakeoverOpen(true);
  }, [workspaceItems, takeoverWorkItemId]);

  if (!taskId || isDeleted) {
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

  if (!task) {
    return (
      <div className="ch-detail-pane" style={{ padding: 20 }}>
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
    );
  }

  const version = {
    expected_version: task.version,
    expected_control_revision: task.control_revision,
    expected_input_validity_revision: task.input_validity_revision,
  };
  const closed = task.ordinary_progress_closed || !!task.cancellation;
  const paused = task.state === "paused";
  const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const isCancelledOrFailed = task.state === "cancelled" || task.state === "failed";
  const stageBadgeValue = isCancelledOrFailed
    ? task.state
    : stage === "needs_attention"
      ? "blocked"
      : stage === "done"
        ? task.state
        : "running";
  const stageBadgeLabel = task.state === "cancelled"
    ? "已取消"
    : task.state === "failed"
      ? "执行失败"
      : (TASK_STAGE_LABELS[stage] ?? stage);
  const needsHumanTest = task.attention?.kind === "human_test";
  const hasRunningAgent = !!agent?.sessions.some(s =>
    s.runs.some(r => r.state === "running" || r.state === "queued"),
  );
  const activeWorkspaceItem = workspaceItems.find(item => item.work_item_id === takeoverWorkItemId)
    ?? workspaceItems[0]
    ?? null;
  const hasHumanOwnedHandoff = workspaceItems.some(
    item => item.handoff_state && item.handoff_state !== "agent_owned",
  );

  const startLock = `task:${task.task_id}:start`;
  const toggleLock = `task:${task.task_id}:toggle`;
  const cancelLock = `task:${task.task_id}:cancel`;
  const deleteLock = `task:${task.task_id}:delete`;
  const reconcileLock = `task:${task.task_id}:reconcile`;

  const starting = taskAction.isRunning("start");
  const toggling = taskAction.isRunning("toggle");
  const reconciling = taskAction.isRunning("reconcile");
  const cancelling = cancelAction.isRunning("cancel");
  const deleting = deleteAction.isRunning("delete");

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

  const jumpTab = (next: TaskTab) => {
    setActiveTab(resolveMainTab(next));
    if (next === "human_test") setTestSubTab("human");
    else if (next === "verification") setTestSubTab("auto");
  };

  const startTask = () => {
    if (starting) return;
    void taskAction.run(`${taskPath(task.task_id)}/start`, version, "POST", {
      actionKey: "start",
      lockKey: startLock,
    });
  };

  const pauseOrResume = () => {
    if (toggling) return;
    void taskAction.run(`${taskPath(task.task_id)}/${paused ? "resume" : "pause"}`, version, "POST", {
      actionKey: "toggle",
      lockKey: toggleLock,
    });
  };

  const reconcileTask = () => {
    if (reconciling) return;
    void taskAction.run(`${taskPath(task.task_id)}/reconcile`, {
      expected_version: task.version,
      expected_control_revision: task.control_revision,
      purpose: task.cancellation ? "cancellation" : "completion",
    }, "POST", {
      actionKey: "reconcile",
      lockKey: reconcileLock,
    });
  };

  const diffDisabledReason = !canReadDiff
    ? "没有读取工作区差异的权限"
    : materializedItems.length === 0
      ? "等待工作区代码准备就绪后可查看改动"
      : undefined;
  const takeoverDisabledReason = task.state === "draft"
    ? "启动任务并准备工作区后可人工接管"
    : workspaceItems.length === 0
      ? "开发会话准备好工作区后可人工接管"
      : undefined;

  const cancelDisabledReason = hub.whyCannot("task.cancel", cancelLock)
    ?? (task.cancellation ? "已提交取消，等待后台停止" : undefined);
  const deleteDisabledReason = hub.whyCannot("task.cancel", deleteLock);
  const reconcileActionPerm = task.cancellation ? "task.cancel" : "task.command";

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>{task.declaration.title}</span>
              <StatusBadge
                value={stageBadgeValue}
                domain="task"
                label={stageBadgeLabel}
              />
              <span className="ch-code-tag">{task.collaboration_mode === "multi" ? "多 Agent 协作" : "单开发"}</span>
            </h2>
            <div className="ch-detail-subtitle">
              <IdChip value={task.task_id} label="任务" />
              {task.delivery_id && (
                <IdChip value={task.delivery_id} label="交付" onClick={() => nav.openDelivery(task.delivery_id!)} />
              )}
            </div>
          </div>

          <div className="ch-btn-group">
            {task.state !== "draft" && (
              <>
                <ActionButton
                  size="sm"
                  disabled={Boolean(diffDisabledReason)}
                  disabledReason={diffDisabledReason}
                  onClick={() => openDiffDrawer()}
                >
                  <IconCode size={12} />
                  <span>查看代码改动</span>
                </ActionButton>
                <ActionButton
                  size="sm"
                  disabled={Boolean(takeoverDisabledReason)}
                  disabledReason={takeoverDisabledReason}
                  onClick={() => openTakeoverModal()}
                >
                  <IconFolder size={12} />
                  <span>{hasHumanOwnedHandoff ? "人工接管（进行中）" : "人工接管"}</span>
                </ActionButton>
              </>
            )}

            {task.state === "draft" && !closed && (
              <ActionButton
                variant="primary"
                size="sm"
                disabled={starting || !hub.can("task.command", startLock)}
                disabledReason={starting ? "正在启动任务…" : hub.whyCannot("task.command", startLock)}
                onClick={startTask}
              >
                <IconPlay size={12} />
                <span>{starting ? "启动中…" : "启动任务"}</span>
              </ActionButton>
            )}
            {!closed && (task.state === "active" || paused) && (
              <ActionButton
                variant={paused ? "primary" : "default"}
                size="sm"
                disabled={toggling || !hub.can("task.command", toggleLock)}
                disabledReason={toggling ? (paused ? "正在继续推进…" : "正在暂停任务…") : hub.whyCannot("task.command", toggleLock)}
                onClick={pauseOrResume}
              >
                {paused && <IconPlay size={12} />}
                <span>{toggling ? (paused ? "继续中…" : "暂停中…") : (paused ? "继续推进" : "暂停")}</span>
              </ActionButton>
            )}

            <div className="ch-menu-wrap" ref={menuRef}>
              <button
                type="button"
                className="ch-btn ch-btn-sm ch-btn-icon"
                aria-label="更多任务操作"
                aria-haspopup="menu"
                aria-expanded={menuOpen}
                title="更多操作"
                onClick={() => setMenuOpen(v => !v)}
              >
                <IconMore size={15} />
              </button>
              {menuOpen && (
                <div className="ch-menu-popover" role="menu">
                  <button
                    type="button"
                    role="menuitem"
                    className="ch-menu-item"
                    disabled={!hub.identity}
                    onClick={() => { setMenuOpen(false); taskQuery.reload(); void hub.refresh(); }}
                  >
                    <IconRefresh size={13} />
                    <span>刷新状态</span>
                  </button>
                  {!closed && (
                    <button
                      type="button"
                      role="menuitem"
                      className="ch-menu-item"
                      disabled={!hub.can("task.cancel", cancelLock) || cancelling}
                      title={cancelDisabledReason}
                      onClick={() => {
                        setMenuOpen(false);
                        cancelAction.clearError();
                        setCancelReason("");
                        setConfirmCancel(true);
                      }}
                    >
                      <IconClose size={13} />
                      <span>{cancelling ? "正在取消…" : "取消任务"}</span>
                    </button>
                  )}
                  <div className="ch-menu-sep" />
                  <button
                    type="button"
                    role="menuitem"
                    className="ch-menu-item danger"
                    disabled={!hub.can("task.cancel", deleteLock) || deleting}
                    title={deleteDisabledReason}
                    onClick={() => {
                      setMenuOpen(false);
                      deleteAction.clearError();
                      setConfirmDelete(true);
                    }}
                  >
                    <IconTrash size={13} />
                    <span>{deleting ? "正在删除…" : "删除任务"}</span>
                  </button>
                </div>
              )}
            </div>
          </div>
        </div>

        <div className="ch-tabs" role="tablist" aria-label="任务视图切换">
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={activeTab === "overview"}
            onClick={() => setActiveTab("overview")}
          >
            <span>概览</span>
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={activeTab === "agent"}
            onClick={() => setActiveTab("agent")}
          >
            <span>开发与会话</span>
            {hasRunningAgent && <span className="ch-live-dot active" />}
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={activeTab === "verification"}
            onClick={() => {
              setActiveTab("verification");
              if (needsHumanTest) setTestSubTab("human");
            }}
          >
            <span>验收与测试</span>
            {needsHumanTest && <span className="ch-tab-dot" title="需要人工测试" />}
          </button>
          <button
            type="button"
            role="tab"
            className="ch-tab"
            aria-selected={activeTab === "merge_resources"}
            onClick={() => setActiveTab("merge_resources")}
          >
            <span>合入与资源</span>
            {task.blockers.length > 0 && task.state !== "completed" && (
              <span className="ch-tab-badge warn">{task.blockers.length}</span>
            )}
          </button>
        </div>
      </div>

      <div className="ch-detail-scroll">
        {taskQuery.refreshError && (
          <ErrorNotice
            code={taskQuery.refreshError}
            prefix="任务详情刷新失败，当前显示上次数据"
            tone="warn"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={taskQuery.reload}>重试</button>}
          />
        )}
        {taskAction.error && (
          <ErrorNotice
            code={taskAction.error}
            prefix="任务操作未完成"
            action={renderPendingRetry(taskAction)}
          />
        )}

        {activeTab === "overview" && (
          <TaskAutoSummary
            hub={hub}
            task={task}
            agent={agent}
            diffIntent={diffIntent}
            nav={nav}
            onSwitchTab={jumpTab}
            onResume={pauseOrResume}
            onOpenTakeover={() => openTakeoverModal()}
            onOpenDiff={openDiffDrawer}
            canOpenDiff={!diffDisabledReason}
          />
        )}

        {activeTab === "agent" && (
          <AgentPanel
            hub={hub}
            task={task}
            nav={nav}
            progress={progress}
            onOpenTakeover={openTakeoverModal}
          />
        )}

        {activeTab === "verification" && (
          <div className="ch-form-stack">
            <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
              <SegmentedControl
                value={testSubTab}
                onChange={setTestSubTab}
                ariaLabel="验收与测试分类"
                options={[
                  { value: "auto", label: "自动验收" },
                  { value: "human", label: needsHumanTest ? "人工测试（待处理）" : "人工测试与预览" },
                ]}
              />
            </div>

            {testSubTab === "auto" ? (
              <VerificationPanel hub={hub} task={task} jumpTarget={verificationIntent} nav={nav} />
            ) : (
              <HumanTestPanel hub={hub} task={task} nav={nav} />
            )}
          </div>
        )}

        {activeTab === "merge_resources" && (
          <div className="ch-form-stack">
            {task.state !== "draft" ? (
              <MergeTaskProgress hub={hub} task={task} nav={nav} onAccept={setAcceptingItem} />
            ) : (
              <Callout tone="info">任务启动并提交候选代码后，这里会显示合并队列进度。</Callout>
            )}

            {hub.availableActions.includes("resource.read") && (
              <TaskResources hub={hub} taskId={task.task_id} />
            )}

            {task.blockers.length > 0 && (
              <div className="ch-blocker-list">
                <strong style={{ fontSize: 13 }}>当前待满足条件 ({task.blockers.length})</strong>
                {task.blockers.map((blocker, idx) => {
                  const explained = explainCode(blocker.code);
                  const targetId = blocker.object_id ?? task.task_id;
                  const isOp = blocker.object_kind === "operation" && !!blocker.object_id;
                  const isMerge = isOp && blocker.object_id!.startsWith("merge-entry-");
                  return (
                    <div className="ch-blocker-card" key={`${blocker.code}-${targetId}-${idx}`}>
                      <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                        <strong style={{ color: "var(--warn-fg)" }}>{explained.title}</strong>
                        {explained.hint && <span className="ch-muted">{explained.hint}</span>}
                      </div>
                      <IdChip
                        value={targetId}
                        onClick={isMerge
                          ? () => nav.openMergeQueue(blocker.object_id!, task.task_id)
                          : isOp
                            ? () => nav.openOperation(buildOperationJump(blocker.object_id!, { taskId: task.task_id }))
                            : undefined}
                      />
                    </div>
                  );
                })}
              </div>
            )}

            <div className="ch-btn-group">
              <ActionButton
                size="sm"
                disabled={reconciling || !hub.can(reconcileActionPerm, reconcileLock)}
                disabledReason={reconciling ? "正在核对后台状态…" : hub.whyCannot(reconcileActionPerm, reconcileLock)}
                onClick={reconcileTask}
              >
                {reconciling ? "核对中…" : "核对后台状态"}
              </ActionButton>
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openMergeQueue(undefined, task.task_id)}>
                打开合并队列
              </button>
            </div>

            <JsonDrawer value={task} title="查看任务原始 JSON" />
          </div>
        )}
      </div>

      <ModalShell
        open={takeoverOpen}
        title={
          <>
            <IconFolder size={16} />
            <span>人工接管与工作区控制</span>
          </>
        }
        size="xl"
        closeOnBackdrop
        onClose={() => setTakeoverOpen(false)}
      >
        {workspaceItems.length > 1 && (
          <div className="ch-workspace-modal-tabs">
            <span className="ch-muted" style={{ fontSize: 12 }}>选择要接管的工作项：</span>
            <div className="ch-filter-chips" role="tablist" aria-label="选择工作区">
              {workspaceItems.map(item => {
                const work = task.work_items.find(w => w.work_item_id === item.work_item_id);
                const label = work?.assignment ? workItemName(work.assignment.key) : shortenId(item.work_item_id, 6, 4);
                const selected = activeWorkspaceItem?.work_item_id === item.work_item_id;
                return (
                  <button
                    key={item.work_item_id}
                    type="button"
                    role="tab"
                    aria-selected={selected}
                    className={`ch-filter-chip ${selected ? "active" : ""}`}
                    onClick={() => setTakeoverWorkItemId(item.work_item_id)}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
          </div>
        )}
        {activeWorkspaceItem ? (
          <WorkspaceControlDrawer
            key={activeWorkspaceItem.workspace_id}
            hub={hub}
            task={task}
            nav={nav}
            version={version}
            item={activeWorkspaceItem}
            onRefresh={() => progress.summary.load(progress.summaryRoute)}
          />
        ) : (
          <Callout tone="info">开发会话准备好工作区后，即可在这里接管并编辑文件。</Callout>
        )}
      </ModalShell>

      <ConfirmDialog
        open={confirmCancel}
        title="确认取消此任务？"
        confirmLabel="确认取消"
        busy={cancelling}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              进行中的步骤会停止，已改动的代码会保留。
            </p>
            <label className="ch-field">
              <span className="ch-field-label">取消原因</span>
              <input
                className="ch-input"
                value={cancelReason}
                maxLength={160}
                disabled={cancelling}
                onChange={e => setCancelReason(e.target.value)}
                placeholder="例如：需求变更，改用新方案"
              />
            </label>
            {cancelAction.error && (
              <ErrorNotice
                code={cancelAction.error}
                prefix="取消任务失败"
                action={renderPendingRetry(cancelAction)}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (!cancelling) {
            cancelAction.clearError();
            setConfirmCancel(false);
          }
        }}
        onConfirm={() => {
          if (cancelling) return;
          void (async () => {
            const reason = cancelReason.trim() || "用户主动取消";
            const outcome = await cancelAction.run(`${taskPath(task.task_id)}/cancel`, {
              expected_version: task.version,
              expected_control_revision: task.control_revision,
              cancel_reason: reason,
            }, "POST", {
              actionKey: "cancel",
              lockKey: cancelLock,
            });
            if (outcome.ok) {
              setConfirmCancel(false);
              setCancelReason("");
            }
          })();
        }}
      />

      <ConfirmDialog
        open={confirmDelete}
        title="确认删除此任务？"
        confirmLabel="确认删除"
        busy={deleting}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              确定删除 <strong>{task.declaration.title}</strong>？删除后无法恢复。
            </p>
            {deleteAction.error && (
              <ErrorNotice
                code={deleteAction.error}
                prefix="删除任务失败"
                action={renderPendingRetry(deleteAction)}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (!deleting) {
            deleteAction.clearError();
            setConfirmDelete(false);
          }
        }}
        onConfirm={() => {
          if (deleting) return;
          void (async () => {
            const outcome = await deleteAction.run(`${taskPath(task.task_id)}/delete`, version, "POST", {
              actionKey: "delete",
              lockKey: deleteLock,
            });
            if (outcome.ok) setConfirmDelete(false);
          })();
        }}
      />

      {acceptingItem && (
        <WorkItemAcceptModal
          hub={hub}
          task={task}
          workItem={acceptingItem}
          close={() => setAcceptingItem(null)}
        />
      )}
    </article>
  );
}
