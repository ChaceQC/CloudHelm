import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { taskPath } from "../../api";
import { HumanTestPanel } from "../../HumanTestPanel";
import { shortenId } from "../../lib/format";
import type {
  AppNavigation,
  TaskDiffIntent,
  TaskTab,
  VerificationJumpTarget,
} from "../../lib/navigation";
import { useCommandAction } from "../../lib/useCommandAction";
import { useScopedQuery } from "../../lib/useScopedQuery";
import { useTaskMergeQueue } from "../../lib/useTaskMergeQueue";
import type {
  GitPushConfigView,
  HumanTestSession,
  ModelConfigCatalogView,
  RepositoryListView,
  Task,
  TaskAgentSessionSummary,
  TaskAgentSummary,
  TaskReworkView,
  TaskSummaryItem,
  VerificationListView,
  WorkItem,
} from "../../types";
import type { Hub } from "../../useHub";
import { VerificationPanel } from "../../VerificationPanel";
import {
  AgentComposer,
  AgentThreadFeed,
  NewTaskEmptyStage,
  SessionTrackBar,
  shortBranchName,
  useAgentSessionThread,
} from "../agent-conversation";
import { AgentSpecialistAndRework } from "../AgentSpecialistAndRework";
import { CompletionReportView } from "../CompletionReportView";
import { ConfirmDialog } from "../ConfirmDialog";
import type { DeliveryProgressView } from "../DeliveryProgress";
import { IconCheckCircle, IconEye, IconFileCheck, IconFolder, IconPlay, IconShield, IconTasks } from "../Icons";
import { ModalShell } from "../ModalShell";
import { ActionButton, Callout, EmptyState, ErrorNotice, KeyValueGrid } from "../Primitives";
import { WorkItemAcceptModal } from "../WorkItemAcceptModal";
import { WorkspaceControlDrawer } from "../WorkspaceControlDrawer";
import { TaskContextRail } from "./TaskContextRail";
import { TaskInlineCards } from "./TaskInlineCards";

export interface ConversationalWorkspaceProps {
  hub: Hub;
  nav: AppNavigation;
  taskId: string;
  summaryItem?: TaskSummaryItem | null;
  creatingMode: boolean;
  createFocusSignal: number;
  inspectorCollapsed: boolean;
  inspectorIsOverlay: boolean;
  tabIntent?: { tab: TaskTab; nonce: number } | null;
  diffIntent?: TaskDiffIntent | null;
  verificationIntent?: VerificationJumpTarget | null;
  onTaskCreated: (taskId: string) => void;
  onStartNewTask: () => void;
  onOpenRawDeclaration: () => void;
  onCloseInspectorOverlay: () => void;
  onTaskDeleted?: (taskId: string) => void;
}

function pickPrimarySession(sessions: readonly TaskAgentSessionSummary[]): TaskAgentSessionSummary | null {
  if (sessions.length === 0) return null;
  return sessions.find(s => s.session_kind === "primary" && s.parent_session_id === null)
    ?? sessions.find(s => s.parent_session_id === null)
    ?? sessions[0];
}

export function ConversationalWorkspace({
  hub,
  nav,
  taskId,
  summaryItem,
  creatingMode,
  createFocusSignal,
  inspectorCollapsed,
  inspectorIsOverlay,
  tabIntent,
  diffIntent,
  verificationIntent,
  onTaskCreated,
  onStartNewTask,
  onOpenRawDeclaration,
  onCloseInspectorOverlay,
  onTaskDeleted,
}: ConversationalWorkspaceProps) {
  const projectId = hub.project?.project_id ?? "";
  const canRead = hub.availableActions.includes("resource.read");
  const canQueryOps = hub.availableActions.includes("operation.query");
  const canReadFull = canRead && canQueryOps;
  const deletedTasks = hub.deletedIdsOf("task");
  const isDeleted = Boolean(taskId && deletedTasks.has(taskId));
  const showEmptyStage = creatingMode || !taskId || isDeleted;

  // 对话轨道与弹窗状态
  const [selectedSessionId, setSelectedSessionId] = useState("");
  const [composerFocusSignal, setComposerFocusSignal] = useState(0);
  const [takeoverOpen, setTakeoverOpen] = useState(false);
  const [takeoverWorkItemId, setTakeoverWorkItemId] = useState<string | null>(null);
  const [verificationOpen, setVerificationOpen] = useState(false);
  const [localVerifyIntent, setLocalVerifyIntent] = useState<VerificationJumpTarget | null>(null);
  const [humanTestOpen, setHumanTestOpen] = useState(false);
  const [completionOpen, setCompletionOpen] = useState(false);
  const [reworkOpen, setReworkOpen] = useState(false);
  const [acceptingItem, setAcceptingItem] = useState<WorkItem | null>(null);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [cancelReason, setCancelReason] = useState("");
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [stoppingSubagentId, setStoppingSubagentId] = useState<string | null>(null);
  const [stoppingSubagentIds, setStoppingSubagentIds] = useState<Set<string>>(() => new Set());
  const [confirmPushOpen, setConfirmPushOpen] = useState(false);
  const [pushNotice, setPushNotice] = useState("");

  const handledDiffNonce = useRef(0);
  const handledTabNonce = useRef(0);
  const handledVerifyNonce = useRef(0);
  const localVerifyNonce = useRef(0);

  const taskAction = useCommandAction(hub);
  const cancelAction = useCommandAction(hub);
  const deleteAction = useCommandAction(hub);
  const pushAction = useCommandAction(hub);

  useEffect(() => {
    if (taskId && isDeleted) onTaskDeleted?.(taskId);
  }, [taskId, isDeleted, onTaskDeleted]);

  useEffect(() => {
    setSelectedSessionId("");
    setTakeoverOpen(false);
    setTakeoverWorkItemId(null);
    setVerificationOpen(false);
    setLocalVerifyIntent(null);
    setHumanTestOpen(false);
    setCompletionOpen(false);
    setReworkOpen(false);
    setAcceptingItem(null);
    setConfirmCancel(false);
    setCancelReason("");
    setConfirmDelete(false);
    setStoppingSubagentId(null);
    setConfirmPushOpen(false);
    setPushNotice("");
    taskAction.clearError();
    cancelAction.clearError();
    deleteAction.clearError();
    pushAction.clearError();
  }, [taskId, taskAction.clearError, cancelAction.clearError, deleteAction.clearError, pushAction.clearError]);

  const activeTaskId = showEmptyStage ? "" : taskId;

  // 1. 核心数据查询（全部静默监听对应域，不干扰会话实时流）
  const taskQuery = useScopedQuery<Task>({
    hub,
    route: activeTaskId ? taskPath(activeTaskId) : undefined,
    enabled: Boolean(activeTaskId && canRead),
    resetKey: `${hub.generation ?? ""}\0ws-task\0${activeTaskId}`,
    deps: [hub.domainRevs.tasks],
  });
  const task = !showEmptyStage ? (taskQuery.data ?? null) : null;

  const agentQuery = useScopedQuery<TaskAgentSummary>({
    hub,
    route: activeTaskId ? `${taskPath(activeTaskId)}/agent-summary` : undefined,
    enabled: Boolean(activeTaskId && canReadFull && (!task || task.state !== "draft")),
    resetKey: `${hub.generation ?? ""}\0ws-agent\0${activeTaskId}`,
    deps: [hub.domainRevs.tasks],
  });
  const agent = activeTaskId && agentQuery.data?.task_id === activeTaskId ? agentQuery.data : null;

  const modelsQuery = useScopedQuery<ModelConfigCatalogView>({
    hub,
    route: projectId ? `/api/projects/${encodeURIComponent(projectId)}/model-configs` : undefined,
    enabled: Boolean(activeTaskId && projectId && canRead),
    resetKey: `${hub.generation ?? ""}\0ws-models\0${projectId}`,
    deps: [hub.domainRevs.project],
  });

  const verificationsQuery = useScopedQuery<VerificationListView>({
    hub,
    route: activeTaskId ? `${taskPath(activeTaskId)}/verifications` : undefined,
    enabled: Boolean(activeTaskId && canReadFull && task && task.state !== "draft"),
    resetKey: `${hub.generation ?? ""}\0ws-verifications\0${activeTaskId}`,
    deps: [task?.version, hub.domainRevs.tasks],
  });
  const reports = verificationsQuery.data?.items ?? [];

  const reworkQuery = useScopedQuery<TaskReworkView>({
    hub,
    route: activeTaskId ? `${taskPath(activeTaskId)}/rework` : undefined,
    enabled: Boolean(activeTaskId && canReadFull && task && task.state !== "draft"),
    resetKey: `${hub.generation ?? ""}\0ws-rework\0${activeTaskId}`,
    deps: [task?.version, hub.domainRevs.tasks],
  });
  const reworkIssues = reworkQuery.data?.issues ?? [];

  const humanTestsQuery = useScopedQuery<HumanTestSession[]>({
    hub,
    route: activeTaskId ? `${taskPath(activeTaskId)}/human-tests` : undefined,
    enabled: Boolean(activeTaskId && canRead && task && task.state !== "draft"),
    resetKey: `${hub.generation ?? ""}\0ws-human-tests\0${activeTaskId}`,
    deps: [task?.version, hub.domainRevs.tasks],
  });
  const humanTests = humanTestsQuery.data ?? [];

  const deliveryQuery = useScopedQuery<DeliveryProgressView>({
    hub,
    route: task?.delivery_id && canReadFull
      ? `/api/projects/${encodeURIComponent(task.project_id)}/deliveries/${encodeURIComponent(task.delivery_id)}`
      : undefined,
    enabled: Boolean(task?.delivery_id && canReadFull),
    resetKey: `${hub.generation ?? ""}\0ws-delivery\0${task?.delivery_id ?? ""}`,
    deps: [task?.version, hub.domainRevs.tasks, hub.domainRevs.mergeQueue, hub.domainRevs.deliveries, hub.domainRevs.deployments],
  });
  const delivery = task?.delivery_id && deliveryQuery.data?.delivery_id === task.delivery_id
    ? deliveryQuery.data
    : null;

  const mergeQueue = useTaskMergeQueue(hub, task ?? undefined);

  // 2. 会话轨道管理与实时流
  const sessions = agent?.sessions ?? [];
  const primarySession = useMemo(() => pickPrimarySession(sessions), [sessions]);
  const activeSession = useMemo(() => {
    if (sessions.length === 0) return null;
    if (selectedSessionId) {
      const found = sessions.find(s => s.session_id === selectedSessionId);
      if (found) return found;
    }
    return primarySession;
  }, [sessions, selectedSessionId, primarySession]);
  const activeSessionId = activeSession?.session_id ?? "";

  const handleSubagentHint = useCallback(() => {
    agentQuery.reload();
  }, [agentQuery.reload]);

  const handleRefreshSummary = useCallback(() => {
    agentQuery.reload();
    taskQuery.reload();
  }, [agentQuery.reload, taskQuery.reload]);

  const thread = useAgentSessionThread({
    hub,
    taskId: activeTaskId,
    sessionId: activeSessionId,
    sessionSummary: activeSession,
    onSubagentHint: handleSubagentHint,
    onRefreshSummary: handleRefreshSummary,
    enabled: Boolean(activeTaskId && activeSessionId),
  });

  // 3. 工作区与 Diff 入口
  const workspaceItems = useMemo(
    () => (agent?.work_items ?? []).filter(item => Boolean(item.workspace_id)),
    [agent],
  );
  const materializedItems = useMemo(
    () => (agent?.work_items ?? []).filter(item => Boolean(item.materialization_operation_id)),
    [agent],
  );
  const primaryWorkItemId = useMemo(() => {
    if (!task) return undefined;
    const req = task.work_items.find(item => item.required);
    const reqMat = req ? materializedItems.find(item => item.work_item_id === req.work_item_id) : undefined;
    return reqMat?.work_item_id
      ?? materializedItems[0]?.work_item_id
      ?? workspaceItems[0]?.work_item_id
      ?? task.work_items[0]?.work_item_id;
  }, [task, materializedItems, workspaceItems]);

  const activeWorkspaceItem = workspaceItems.find(item => item.work_item_id === takeoverWorkItemId)
    ?? workspaceItems[0]
    ?? null;
  const hasHumanOwnedLock = workspaceItems.some(
    item => item.handoff_state === "human_owned"
      || item.handoff_state === "return_pending"
      || item.handoff_state === "handoff_pending",
  );

  const openDiffDrawer = useCallback((overrideWorkItemId?: string) => {
    if (!task || !canReadFull) return;
    const targetId = overrideWorkItemId ?? primaryWorkItemId;
    if (!targetId) return;
    nav.openDrawer({
      kind: "diff",
      taskId: task.task_id,
      workItemId: targetId,
      title: `${task.declaration.title} · 代码改动`,
    });
  }, [task, canReadFull, primaryWorkItemId, nav]);

  const openTakeoverModal = useCallback((workItemId?: string) => {
    if (workItemId) {
      setTakeoverWorkItemId(workItemId);
    } else if (workspaceItems.length > 0 && !workspaceItems.some(w => w.work_item_id === takeoverWorkItemId)) {
      const human = workspaceItems.find(w => w.handoff_state && w.handoff_state !== "agent_owned");
      setTakeoverWorkItemId((human ?? workspaceItems[0]).work_item_id);
    }
    setTakeoverOpen(true);
  }, [workspaceItems, takeoverWorkItemId]);

  // 4. 消费外部跳转意图（openDiff / tab / verification）
  useEffect(() => {
    if (!diffIntent || !task || diffIntent.taskId !== task.task_id || !canReadFull) return;
    if (handledDiffNonce.current === diffIntent.nonce) return;
    if (materializedItems.length === 0) return;
    handledDiffNonce.current = diffIntent.nonce;
    openDiffDrawer(materializedItems[0].work_item_id);
  }, [diffIntent, task, canReadFull, materializedItems, openDiffDrawer]);

  useEffect(() => {
    if (!tabIntent || !task || handledTabNonce.current === tabIntent.nonce) return;
    handledTabNonce.current = tabIntent.nonce;
    if (tabIntent.tab === "verification") setVerificationOpen(true);
    else if (tabIntent.tab === "human_test") setHumanTestOpen(true);
  }, [tabIntent, task]);

  useEffect(() => {
    if (!verificationIntent || !task || verificationIntent.taskId !== task.task_id) return;
    if (handledVerifyNonce.current === verificationIntent.nonce) return;
    handledVerifyNonce.current = verificationIntent.nonce;
    setLocalVerifyIntent(verificationIntent);
    setVerificationOpen(true);
  }, [verificationIntent, task]);

  const openVerificationModal = useCallback((reportId?: string) => {
    if (task && reportId) {
      setLocalVerifyIntent({
        taskId: task.task_id,
        reportId,
        nonce: ++localVerifyNonce.current,
      });
    }
    setVerificationOpen(true);
  }, [task]);

  // 5. 任务控制命令（启动 / 暂停 / 继续 / 取消 / 删除 / 停止子会话 / 推送远端）
  const versionTriple = useMemo(() => ({
    version: Math.max(task?.version ?? 0, agent?.version ?? 0),
    control_revision: Math.max(task?.control_revision ?? 0, agent?.control_revision ?? 0),
    input_validity_revision: Math.max(task?.input_validity_revision ?? 0, agent?.input_validity_revision ?? 0),
  }), [task, agent]);

  const versionGuard = useMemo(() => ({
    expected_version: versionTriple.version,
    expected_control_revision: versionTriple.control_revision,
    expected_input_validity_revision: versionTriple.input_validity_revision,
  }), [versionTriple]);

  const startTask = () => {
    if (!task || taskAction.isRunning("start")) return;
    void taskAction.run(`${taskPath(task.task_id)}/start`, versionGuard, "POST", {
      actionKey: "start",
      lockKey: `task:${task.task_id}:start`,
    });
  };

  const pauseOrResume = () => {
    if (!task || taskAction.isRunning("toggle")) return;
    const endpoint = task.state === "paused" ? "resume" : "pause";
    void taskAction.run(`${taskPath(task.task_id)}/${endpoint}`, versionGuard, "POST", {
      actionKey: "toggle",
      lockKey: `task:${task.task_id}:toggle`,
    });
  };

  const submitCancel = () => {
    if (!task || cancelAction.isRunning("cancel")) return;
    void cancelAction.run(
      `${taskPath(task.task_id)}/cancel`,
      {
        expected_version: versionTriple.version,
        expected_control_revision: versionTriple.control_revision,
        cancel_reason: cancelReason.trim() || "用户主动取消",
      },
      "POST",
      { actionKey: "cancel", lockKey: `task:${task.task_id}:cancel` },
    ).then(outcome => {
      if (outcome.ok) {
        setConfirmCancel(false);
        setCancelReason("");
      }
    });
  };

  const submitDelete = () => {
    if (!task || deleteAction.isRunning("delete")) return;
    const deletedId = task.task_id;
    void deleteAction.run(`${taskPath(deletedId)}/delete`, versionGuard, "POST", {
      actionKey: "delete",
      lockKey: `task:${deletedId}:delete`,
    }).then(outcome => {
      if (outcome.ok) {
        setConfirmDelete(false);
        onTaskDeleted?.(deletedId);
      }
    });
  };

  const confirmStopSubagent = async () => {
    if (!task || !stoppingSubagentId) return;
    const targetSessionId = stoppingSubagentId;
    setStoppingSubagentIds(prev => new Set(prev).add(targetSessionId));
    try {
      const outcome = await hub.command(
        `${taskPath(task.task_id)}/agent-sessions/${encodeURIComponent(targetSessionId)}/stop`,
        { ...versionGuard, reason: "用户手动停止子会话" },
        "POST",
        { lockKey: `session:${targetSessionId}:stop` },
      );
      if (outcome.ok) {
        setStoppingSubagentId(null);
        agentQuery.reload();
      }
    } finally {
      setStoppingSubagentIds(prev => {
        const next = new Set(prev);
        next.delete(targetSessionId);
        return next;
      });
    }
  };

  // 完成报告弹窗中的远端推送查询
  const pushLockKey = projectId ? `git-push:${projectId}` : undefined;
  const pushTargetQuery = useScopedQuery<{
    repositoryId: string | null;
    remoteUrl: string | null;
    sourceBranch: string;
    remoteBranch: string;
    projectRevision?: number;
  }>({
    hub,
    enabled: Boolean(confirmPushOpen && projectId && task),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${activeTaskId}\0ws-push`,
    deps: [hub.domainRevs.project, confirmPushOpen],
    fetcher: async isCurrent => {
      const repos = await hub.query<RepositoryListView>(
        `/api/projects/${encodeURIComponent(projectId)}/repositories`,
        isCurrent,
      ).catch(() => null);
      const srcId = task?.declaration.source_ref.object_id;
      const repo = repos?.items.find(r => r.repository_id === srcId || r.source.source_id === srcId)
        ?? repos?.items[0]
        ?? null;
      const cfg = repo
        ? await hub.query<GitPushConfigView>(
            `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(repo.repository_id)}/push-config`,
            isCurrent,
          ).catch(() => null)
        : null;
      const registeredBranch = shortBranchName(repo?.target_branch);
      const sourceBranch = shortBranchName(task?.declaration.target_branch ?? registeredBranch);
      const remoteBranch = sourceBranch === registeredBranch && cfg?.remote_branch
        ? shortBranchName(cfg.remote_branch)
        : sourceBranch;
      return {
        repositoryId: repo?.repository_id ?? null,
        remoteUrl: cfg?.repository_url || repo?.repository_url || null,
        sourceBranch,
        remoteBranch,
        projectRevision: cfg?.project_revision,
      };
    },
  });

  const handleConfirmPushRemote = async () => {
    const project = hub.project;
    const target = pushTargetQuery.data;
    if (!project || !task || !target?.repositoryId || pushAction.isRunning("push")) return;
    setPushNotice("");
    const outcome = await pushAction.run(
      `/api/projects/${encodeURIComponent(project.project_id)}/repositories/${encodeURIComponent(target.repositoryId)}/pushes`,
      {
        expected_project_revision: Math.max(project.revision, target.projectRevision ?? 0),
        delivery_id: task.delivery_id,
        source_branch: task.declaration.target_branch,
      },
      "POST",
      { actionKey: "push", lockKey: pushLockKey },
    );
    if (outcome.ok) {
      setPushNotice("已提交推送任务，可在「设置 → 代码仓库」查看推送状态。");
      setConfirmPushOpen(false);
    }
  };

  if (showEmptyStage) {
    return (
      <div className="ch-workspace-layout">
        <main className="ch-workspace-main" aria-label="对话工作区">
          <NewTaskEmptyStage
            hub={hub}
            onTaskCreated={onTaskCreated}
            onOpenSettings={tab => nav.openSettings(tab)}
            onOpenRawDeclaration={onOpenRawDeclaration}
            focusSignal={createFocusSignal}
          />
        </main>
      </div>
    );
  }

  if (!task) {
    return (
      <div className="ch-workspace-layout">
        <main className="ch-workspace-main" aria-label="对话工作区">
          <div className="ch-single-pane">
            {taskQuery.error ? (
              <ErrorNotice
                code={taskQuery.error}
                prefix="读取任务详情失败"
                action={<button type="button" className="ch-btn ch-btn-sm" onClick={taskQuery.reload}>重试</button>}
              />
            ) : (
              <EmptyState icon={<IconTasks size={20} />} title="正在加载任务工作台…" />
            )}
          </div>
        </main>
      </div>
    );
  }

  const diffDisabledReason = !canReadFull
    ? "没有读取工作区差异的权限"
    : materializedItems.length === 0
      ? "等待工作区代码准备就绪后可查看改动"
      : undefined;
  const takeoverDisabledReason = task.state === "draft"
    ? "启动任务并准备工作区后可人工接管"
    : workspaceItems.length === 0
      ? "开发会话准备好工作区后可人工接管"
      : undefined;

  const acceptableWorkItems = mergeQueue.acceptances.map(entry => entry.item);
  const taskTerminal = task.state === "completed" || task.state === "cancelled";
  const livePushPending = pushAction.pendingConflict
    ? hub.pending.find(item => item.idempotency_key === pushAction.pendingConflict!.idempotency_key) ?? null
    : null;

  return (
    <div className="ch-workspace-layout">
      <main className="ch-workspace-main" aria-label="对话工作区">
        <div className="ch-conv-stage">
          {sessions.length > 0 && (
            <SessionTrackBar
              sessions={sessions}
              activeSessionId={activeSessionId}
              onSelectSession={setSelectedSessionId}
            />
          )}

          {(taskQuery.refreshError || taskAction.error) && (
            <div className="ch-workspace-alert-strip">
              <div className="ch-workspace-alert-inner ch-stack-xs">
                {taskQuery.refreshError && (
                  <ErrorNotice
                    code={taskQuery.refreshError}
                    prefix="后台刷新任务失败（仍显示上次数据）"
                    tone="warn"
                    action={<button type="button" className="ch-btn ch-btn-xs" onClick={taskQuery.reload}>重试</button>}
                  />
                )}
                {taskAction.error && (
                  <ErrorNotice code={taskAction.error} prefix="任务操作未完成" />
                )}
              </div>
            </div>
          )}

          {task.state === "draft" && !activeSessionId ? (
            <div className="ch-workspace-draft-stage">
              <section className="ch-workspace-draft-card">
                <h2 style={{ margin: 0, fontSize: 18 }}>{task.declaration.title}</h2>
                <p className="ch-secondary" style={{ margin: 0, whiteSpace: "pre-wrap" }}>
                  {task.declaration.goal}
                </p>
                <Callout tone="info" title="任务处于草稿状态">
                  启动任务后会自动准备工作区并开启主会话，你可以在这里与 Agent 持续对话推进。
                </Callout>
                <div className="ch-btn-group">
                  <ActionButton
                    variant="primary"
                    disabled={!hub.can("task.command") || taskAction.isRunning("start")}
                    disabledReason={hub.whyCannot("task.command")}
                    onClick={startTask}
                  >
                    <IconPlay size={14} />
                    <span>{taskAction.isRunning("start") ? "正在启动…" : "启动任务并开始开发"}</span>
                  </ActionButton>
                </div>
              </section>
            </div>
          ) : !activeSessionId ? (
            <div className="ch-single-pane">
              {agentQuery.error ? (
                <ErrorNotice
                  code={agentQuery.error}
                  prefix="读取任务会话失败"
                  action={<button type="button" className="ch-btn ch-btn-sm" onClick={agentQuery.reload}>重试</button>}
                />
              ) : (
                <EmptyState
                  icon={<IconTasks size={20} />}
                  title={agentQuery.loading ? "正在准备会话对话流…" : "正在等待主会话初始化…"}
                  description="任务已启动，后台正在分配工作区与主会话，就绪后会自动显示实时输出。"
                />
              )}
            </div>
          ) : (
            <>
              <AgentThreadFeed
                state={thread.state}
                loading={thread.loading}
                timelineError={thread.timelineError}
                streamConnection={thread.streamConnection}
                streamErrorCode={thread.streamErrorCode}
                sessions={sessions}
                loadToolIo={thread.loadToolIo}
                getCachedToolIo={thread.getCachedToolIo}
                onOpenSession={setSelectedSessionId}
                onContinueSession={id => {
                  setSelectedSessionId(id);
                  setComposerFocusSignal(n => n + 1);
                }}
                onStopSubagent={id => { setStoppingSubagentId(id); }}
                stoppingSessionIds={stoppingSubagentIds}
                canStopSubagent={hub.can("task.command")}
                onOpenOperation={opId => nav.openOperation({ operationId: opId, autoQuery: true })}
                onReloadTimeline={() => { void thread.reloadTimeline(); }}
                onReconnect={thread.reconnectNow}
                inlineCards={(
                  <TaskInlineCards
                    task={task}
                    agent={agent}
                    reports={reports}
                    humanTests={humanTests}
                    mergeView={mergeQueue.view}
                    acceptableWorkItems={acceptableWorkItems}
                    delivery={delivery}
                    nav={nav}
                    onOpenTakeover={() => openTakeoverModal()}
                    onOpenVerification={openVerificationModal}
                    onOpenHumanTest={() => setHumanTestOpen(true)}
                    onOpenCompletionReport={() => setCompletionOpen(true)}
                    onAcceptWorkItem={setAcceptingItem}
                  />
                )}
              />

              <AgentComposer
                hub={hub}
                taskId={task.task_id}
                sessionId={activeSessionId}
                sessionState={thread.state.sessionState}
                versionTriple={versionTriple}
                pendingInputs={thread.state.pendingInputs}
                metrics={thread.state.metrics}
                modelCatalog={modelsQuery.data ?? null}
                sessionPolicy={activeSession?.policy ?? null}
                currentRequest={thread.state.currentRequest}
                taskTerminal={taskTerminal}
                readOnly={hasHumanOwnedLock}
                readOnlyReason={hasHumanOwnedLock
                  ? "当前工作区处于人工接管状态，请先完成编辑并交还工作区后再向 Agent 发送消息。"
                  : undefined}
                focusSignal={composerFocusSignal}
                onAfterWrite={handleRefreshSummary}
                onNewTask={onStartNewTask}
              />
            </>
          )}
        </div>
      </main>

      <TaskContextRail
        hub={hub}
        task={task}
        summaryItem={summaryItem}
        agent={agent}
        activeSession={activeSession}
        liveMetrics={thread.state.metrics}
        mergeView={mergeQueue.view}
        reports={reports}
        reworkIssues={reworkIssues}
        humanTests={humanTests}
        delivery={delivery}
        collapsed={inspectorCollapsed}
        isOverlay={inspectorIsOverlay}
        starting={taskAction.isRunning("start")}
        toggling={taskAction.isRunning("toggle")}
        canOpenDiff={!diffDisabledReason}
        diffDisabledReason={diffDisabledReason}
        takeoverDisabledReason={takeoverDisabledReason}
        nav={nav}
        onCloseOverlay={onCloseInspectorOverlay}
        onStartTask={startTask}
        onPauseOrResume={pauseOrResume}
        onOpenCancel={() => {
          cancelAction.clearError();
          setCancelReason("");
          setConfirmCancel(true);
        }}
        onOpenDelete={() => {
          deleteAction.clearError();
          setConfirmDelete(true);
        }}
        onOpenDiff={() => openDiffDrawer()}
        onOpenTakeover={() => openTakeoverModal()}
        onOpenVerification={openVerificationModal}
        onOpenHumanTest={() => setHumanTestOpen(true)}
        onOpenCompletionReport={() => setCompletionOpen(true)}
        onOpenRework={() => setReworkOpen(true)}
        onRefreshAgent={handleRefreshSummary}
      />

      {/* 人工接管与工作区控制弹窗 */}
      <ModalShell
        open={takeoverOpen}
        size="xl"
        closeOnBackdrop
        onClose={() => setTakeoverOpen(false)}
        title={<><IconFolder size={16} /><span>人工接管与工作区控制</span></>}
      >
        {workspaceItems.length > 1 && (
          <div className="ch-workspace-modal-tabs">
            <span className="ch-muted">选择要接管的工作项：</span>
            <div className="ch-filter-chips" role="tablist" aria-label="选择工作区">
              {workspaceItems.map(item => {
                const work = task.work_items.find(w => w.work_item_id === item.work_item_id);
                const label = work?.required ? "主工作项" : `子工作项 · ${shortenId(item.work_item_id, 6, 4)}`;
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
            version={versionGuard}
            item={activeWorkspaceItem}
            onRefresh={handleRefreshSummary}
          />
        ) : (
          <Callout tone="info">开发会话准备好工作区后，即可在这里接管并编辑文件。</Callout>
        )}
      </ModalShell>

      {/* 正式验收报告弹窗 */}
      <ModalShell
        open={verificationOpen}
        size="xl"
        closeOnBackdrop
        onClose={() => setVerificationOpen(false)}
        title={<><IconFileCheck size={16} /><span>正式验收报告</span></>}
      >
        <VerificationPanel hub={hub} task={task} jumpTarget={localVerifyIntent ?? verificationIntent} nav={nav} />
      </ModalShell>

      {/* 人工测试弹窗 */}
      <ModalShell
        open={humanTestOpen}
        size="xl"
        closeOnBackdrop
        onClose={() => setHumanTestOpen(false)}
        title={<><IconEye size={16} /><span>人工测试与隔离预览</span></>}
      >
        <HumanTestPanel hub={hub} task={task} nav={nav} />
      </ModalShell>

      {/* 完成报告弹窗 */}
      <ModalShell
        open={completionOpen}
        size="xl"
        closeOnBackdrop
        onClose={() => setCompletionOpen(false)}
        title={<><IconCheckCircle size={16} /><span>只读完成报告</span></>}
      >
        <CompletionReportView
          hub={hub}
          task={task}
          agent={agent ?? undefined}
          latestReport={reports[0]}
          taskHasRelease={Boolean(delivery?.release_id)}
          releaseId={delivery?.release_id ?? null}
          canPushRemote={hub.can("project.manage", pushLockKey)}
          pushingRemote={pushAction.isRunning("push")}
          pushNotice={pushNotice}
          pushError={!confirmPushOpen ? pushAction.error : undefined}
          livePushPending={livePushPending}
          onOpenPushConfirm={() => {
            pushAction.clearError();
            setConfirmPushOpen(true);
          }}
          onRetryPendingPush={livePushPending ? () => {
            void hub.retry(livePushPending).then(outcome => {
              if (outcome.ok) pushAction.clearError();
              else if (outcome.error) pushAction.setError(outcome.error);
            });
          } : undefined}
          onOpenDiff={() => openDiffDrawer()}
          canOpenDiff={!diffDisabledReason}
          nav={nav}
        />
      </ModalShell>

      {/* 返工与专员审查弹窗 */}
      <ModalShell
        open={reworkOpen && Boolean(agent)}
        size="xl"
        closeOnBackdrop
        onClose={() => setReworkOpen(false)}
        title={<><IconShield size={16} /><span>返工问题与专员审查</span></>}
      >
        {agent && (
          <AgentSpecialistAndRework
            hub={hub}
            task={task}
            nav={nav}
            agent={agent}
            version={versionGuard}
            currency={agent.budget.currency}
            onRunQueued={handleRefreshSummary}
          />
        )}
      </ModalShell>

      {/* 工作项接受弹窗 */}
      {acceptingItem && (
        <WorkItemAcceptModal
          hub={hub}
          task={task}
          workItem={acceptingItem}
          close={() => setAcceptingItem(null)}
        />
      )}

      {/* 停止子会话二次确认 */}
      <ConfirmDialog
        open={Boolean(stoppingSubagentId)}
        title="确认停止该子 Agent 会话？"
        confirmLabel="确认停止"
        busy={Boolean(stoppingSubagentId && stoppingSubagentIds.has(stoppingSubagentId))}
        description="停止后该子会话当前运行中的步骤会中断，已生成的内容会保留在时间线中。"
        onCancel={() => setStoppingSubagentId(null)}
        onConfirm={() => { void confirmStopSubagent(); }}
      />

      {/* 推送远端确认 */}
      <ConfirmDialog
        open={confirmPushOpen}
        title="确认推送到远端仓库？"
        confirmLabel="确认推送"
        danger
        busy={pushAction.isRunning("push")}
        confirmDisabled={pushTargetQuery.loading || !pushTargetQuery.data?.repositoryId}
        confirmDisabledReason={pushTargetQuery.loading ? "正在读取远端仓库与分支配置" : "当前项目尚未登记代码仓库"}
        description={
          <div className="ch-form-stack">
            <p className="ch-muted">请核对目标分支和远端地址，确认后将提交推送操作。</p>
            {pushTargetQuery.data && (
              <KeyValueGrid
                items={[
                  {
                    label: "目标分支",
                    value: <span className="ch-code-inline">{pushTargetQuery.data.sourceBranch} → {pushTargetQuery.data.remoteBranch}</span>,
                  },
                  {
                    label: "远端地址",
                    value: pushTargetQuery.data.remoteUrl ?? "尚未配置远端地址",
                  },
                ]}
              />
            )}
            {pushAction.error && <ErrorNotice code={pushAction.error} prefix="推送失败" />}
          </div>
        }
        onCancel={() => { if (!pushAction.isRunning("push")) setConfirmPushOpen(false); }}
        onConfirm={() => { void handleConfirmPushRemote(); }}
      />

      {/* 取消任务二次确认 */}
      <ConfirmDialog
        open={confirmCancel}
        title="确认取消此任务？"
        confirmLabel="确认取消"
        busy={cancelAction.isRunning("cancel")}
        description={
          <div className="ch-form-stack">
            <p className="ch-muted">进行中的步骤会停止，已改动的代码会保留。</p>
            <label className="ch-field">
              <span className="ch-field-label">取消原因</span>
              <input
                className="ch-input"
                value={cancelReason}
                maxLength={160}
                disabled={cancelAction.isRunning("cancel")}
                onChange={e => setCancelReason(e.target.value)}
                placeholder="例如：需求变更，改用新方案"
              />
            </label>
            {cancelAction.error && <ErrorNotice code={cancelAction.error} prefix="取消任务失败" />}
          </div>
        }
        onCancel={() => {
          if (!cancelAction.isRunning("cancel")) {
            cancelAction.clearError();
            setConfirmCancel(false);
          }
        }}
        onConfirm={submitCancel}
      />

      {/* 删除任务二次确认 */}
      <ConfirmDialog
        open={confirmDelete}
        title="确认删除此任务？"
        confirmLabel="确认删除"
        busy={deleteAction.isRunning("delete")}
        description={
          <div className="ch-form-stack">
            <p className="ch-muted">
              确定删除 <strong>{task.declaration.title}</strong>？删除后无法恢复。
            </p>
            {deleteAction.error && <ErrorNotice code={deleteAction.error} prefix="删除任务失败" />}
          </div>
        }
        onCancel={() => {
          if (!deleteAction.isRunning("delete")) {
            deleteAction.clearError();
            setConfirmDelete(false);
          }
        }}
        onConfirm={submitDelete}
      />
    </div>
  );
}
