import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useAgentProgress } from "../../AgentPanel";
import { taskPath } from "../../api";
import type { AppNavigation, TaskTab } from "../../lib/navigation";
import { useCommandAction } from "../../lib/useCommandAction";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type { Task, WorkItem } from "../../types";
import type { Hub } from "../../useHub";
import { resolveMainTab, type MainTab, type TestSubTab } from "./taskBlockers";

export function useTaskPanel({
  hub,
  taskId,
  tabIntent,
  nav,
  onTaskDeleted,
}: {
  hub: Hub;
  taskId?: string;
  tabIntent?: { tab: TaskTab; nonce: number } | null;
  nav: AppNavigation;
  onTaskDeleted?: (deletedTaskId: string) => void;
}) {
  const [activeTab, setActiveTab] = useState<MainTab>(() => resolveMainTab(tabIntent?.tab));
  const [testSubTab, setTestSubTab] = useState<TestSubTab>(() =>
    tabIntent?.tab === "human_test" ? "human" : "formal",
  );
  const [menuOpen, setMenuOpen] = useState(false);
  const [takeoverOpen, setTakeoverOpen] = useState(false);
  const [takeoverWorkItemId, setTakeoverWorkItemId] = useState<string | null>(null);
  const [cancelReason, setCancelReason] = useState("");
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [acceptingItem, setAcceptingItem] = useState<WorkItem | null>(null);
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
    else if (tabIntent.tab === "verification") setTestSubTab("formal");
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

  const jumpTab = (next: TaskTab) => {
    setActiveTab(resolveMainTab(next));
    if (next === "human_test") setTestSubTab("human");
    else if (next === "verification") setTestSubTab("formal");
  };

  const version = task
    ? {
      expected_version: task.version,
      expected_control_revision: task.control_revision,
      expected_input_validity_revision: task.input_validity_revision,
    }
    : null;

  const startLock = task ? `task:${task.task_id}:start` : "";
  const toggleLock = task ? `task:${task.task_id}:toggle` : "";
  const cancelLock = task ? `task:${task.task_id}:cancel` : "";
  const deleteLock = task ? `task:${task.task_id}:delete` : "";
  const reconcileLock = task ? `task:${task.task_id}:reconcile` : "";

  const starting = taskAction.isRunning("start");
  const toggling = taskAction.isRunning("toggle");
  const reconciling = taskAction.isRunning("reconcile");
  const cancelling = cancelAction.isRunning("cancel");
  const deleting = deleteAction.isRunning("delete");

  const startTask = () => {
    if (!task || !version || starting) return;
    void taskAction.run(`${taskPath(task.task_id)}/start`, version, "POST", {
      actionKey: "start",
      lockKey: startLock,
    });
  };

  const pauseOrResume = () => {
    if (!task || !version || toggling) return;
    const paused = task.state === "paused";
    void taskAction.run(`${taskPath(task.task_id)}/${paused ? "resume" : "pause"}`, version, "POST", {
      actionKey: "toggle",
      lockKey: toggleLock,
    });
  };

  const reconcileTask = () => {
    if (!task || reconciling) return;
    void taskAction.run(`${taskPath(task.task_id)}/reconcile`, {
      expected_version: task.version,
      expected_control_revision: task.control_revision,
      purpose: task.cancellation ? "cancellation" : "completion",
    }, "POST", {
      actionKey: "reconcile",
      lockKey: reconcileLock,
    });
  };

  const submitCancel = () => {
    if (!task || cancelling) return;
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
  };

  const submitDelete = () => {
    if (!task || !version || deleting) return;
    void (async () => {
      const outcome = await deleteAction.run(`${taskPath(task.task_id)}/delete`, version, "POST", {
        actionKey: "delete",
        lockKey: deleteLock,
      });
      if (outcome.ok) setConfirmDelete(false);
    })();
  };

  return {
    isDeleted,
    taskQuery,
    task,
    progress,
    agent,
    activeTab,
    setActiveTab,
    testSubTab,
    setTestSubTab,
    jumpTab,
    menuOpen,
    setMenuOpen,
    menuRef,
    takeoverOpen,
    setTakeoverOpen,
    takeoverWorkItemId,
    setTakeoverWorkItemId,
    cancelReason,
    setCancelReason,
    confirmCancel,
    setConfirmCancel,
    confirmDelete,
    setConfirmDelete,
    acceptingItem,
    setAcceptingItem,
    materializedItems,
    workspaceItems,
    canReadDiff,
    openDiffDrawer,
    openTakeoverModal,
    taskAction,
    cancelAction,
    deleteAction,
    version,
    startLock,
    toggleLock,
    cancelLock,
    deleteLock,
    reconcileLock,
    starting,
    toggling,
    reconciling,
    cancelling,
    deleting,
    startTask,
    pauseOrResume,
    reconcileTask,
    submitCancel,
    submitDelete,
  };
}
