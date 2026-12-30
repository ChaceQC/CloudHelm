import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type ComponentType,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type ReactNode,
  type RefObject,
} from "react";
import { createPortal } from "react-dom";
import { taskPath } from "../../api";
import { useHubTime } from "../../lib/hubTime";
import type { AppPage } from "../../lib/navigation";
import { explainCode, formatTaskAttentionLabel, TASK_STAGE_LABELS } from "../../lib/status";
import { useCommandAction } from "../../lib/useCommandAction";
import { useUxMode } from "../../lib/uxMode";
import type { SavedAccount, TaskSummaryItem } from "../../types";
import type { Hub } from "../../useHub";
import { ConfirmDialog } from "../ConfirmDialog";
import { AccountQuickMenu } from "./AccountQuickMenu";
import {
  IconBot,
  IconCheck,
  IconChevronRight,
  IconClose,
  IconEdit,
  IconFolder,
  IconInbox,
  IconMore,
  IconPause,
  IconPin,
  IconPlay,
  IconRocket,
  IconSearch,
  IconSettings,
  IconShieldAlert,
  IconStop,
  IconTasks,
  IconTrash,
  IconPlus,
} from "../Icons";
import { useBackdropGuard, useFocusTrap, useOverlayLayer } from "../ModalShell";
import { ErrorNotice } from "../Primitives";
import { ResizablePane } from "../ResizablePane";

export interface TaskThreadSidebarProps {
  hub: Hub;
  page: AppPage;
  collapsed: boolean;
  isOverlay: boolean;
  connected: boolean;
  hasProject: boolean;
  creatingMode: boolean;
  selectedTaskId: string;
  search: string;
  isSearching: boolean;
  searchInputRef?: RefObject<HTMLInputElement | null>;
  activeTasks: readonly TaskSummaryItem[];
  activeLoading: boolean;
  activeLoadingMore: boolean;
  activeHasMore: boolean;
  activeError: string;
  closedTasks: readonly TaskSummaryItem[];
  closedTotalCount: number;
  closedExpanded: boolean;
  closedLoading: boolean;
  closedLoadingMore: boolean;
  closedHasMore: boolean;
  closedError: string;
  inboxCount: number;
  deployBadgeCount: number;
  incidentCount: number;
  userName: string | null;
  onSearchChange: (value: string) => void;
  onSelectTask: (taskId: string) => void;
  onNewTask: () => void;
  onToggleClosedExpanded: () => void;
  onLoadMoreActive: () => void;
  onLoadMoreClosed: () => void;
  onRefreshTasks: () => void;
  onSelectPage: (page: AppPage) => void;
  onOpenConnection: () => void;
  onQuickSwitchAccount?: (account: SavedAccount) => void | Promise<void>;
  onExpandAndSearch: () => void;
  onCloseOverlay: () => void;
  onTaskUpdated?: (task: TaskSummaryItem) => void;
  onTaskDeleted?: (taskId: string) => void;
}

interface SidebarNavItem {
  key: AppPage;
  label: string;
  hint: string;
  icon: ComponentType<{ size?: number }>;
  badge?: number;
  badgeTone?: "warn" | "danger";
  requiresConnection?: boolean;
}

interface ContextMenuState {
  task: TaskSummaryItem;
  left: number;
  top: number;
}

function formatShortRelative(iso: string | null | undefined, nowMs: number): string {
  if (!iso) return "";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return "";
  const diffSec = Math.max(0, Math.floor((nowMs - ms) / 1000));
  if (diffSec < 45) return "刚刚";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours}h`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days}d`;
  const d = new Date(ms);
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

function getTaskDotStyle(task: TaskSummaryItem): { tone: "neutral" | "info" | "warn" | "danger" | "success"; pulse: boolean } {
  if (task.state === "completed") {
    if (task.attention) {
      const tone = task.attention.kind === "failed" || task.attention.kind === "merge_conflict"
        ? "danger"
        : "warn";
      return { tone, pulse: false };
    }
    return { tone: "success", pulse: false };
  }
  if (task.state === "cancelled") return { tone: "neutral", pulse: false };
  if (task.state === "failed") return { tone: "danger", pulse: false };
  if (task.state === "paused") return { tone: "neutral", pulse: false };
  if (task.state === "draft") return { tone: "neutral", pulse: false };
  if (task.state === "waiting_input" || task.attention) return { tone: "warn", pulse: false };
  if (task.stage === "awaiting_reply") return { tone: "neutral", pulse: false };
  return { tone: "info", pulse: true };
}

function formatMetadataError(code: string): string {
  if (code === "task_title_required") return "任务标题不能为空";
  if (code === "resource_revision_conflict") return "任务已被更新，请刷新后重试";
  return explainCode(code).title;
}

function getTaskSecondaryLabel(task: TaskSummaryItem): { text: string; tone: "normal" | "muted" | "warn" | "danger" | "info" } {
  if (task.attention) {
    const label = formatTaskAttentionLabel(task.attention, task.state);
    const tone = task.attention.kind === "failed" || task.attention.kind === "merge_conflict" ? "danger" : "warn";
    return { text: label, tone };
  }
  if (task.state === "completed") return { text: "已完成", tone: "normal" };
  if (task.state === "cancelled") return { text: "已取消", tone: "normal" };
  if (task.state === "failed") return { text: "执行失败", tone: "danger" };
  if (task.state === "paused") return { text: "已暂停", tone: "normal" };
  if (task.state === "draft") return { text: "草稿", tone: "normal" };
  if (task.state === "waiting_input") return { text: "等待回复", tone: "warn" };
  if (task.stage === "awaiting_reply") return { text: "等待回复", tone: "muted" };
  const stageLabel = task.stage ? (TASK_STAGE_LABELS[task.stage] ?? task.stage) : "进行中";
  return { text: stageLabel, tone: "info" };
}

function CollapsedIconTooltip({
  label,
  children,
}: {
  label: string;
  children: ReactNode;
}) {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);

  const show = () => {
    const rect = wrapRef.current?.getBoundingClientRect();
    if (!rect) return;
    const vh = typeof window !== "undefined" ? window.innerHeight : 800;
    setPos({
      left: Math.round(rect.right + 8),
      top: Math.round(Math.min(Math.max(24, rect.top + rect.height / 2), Math.max(24, vh - 24))),
    });
  };

  return (
    <div
      ref={wrapRef}
      style={{ display: "inline-flex" }}
      onMouseEnter={show}
      onMouseLeave={() => setPos(null)}
      onFocus={show}
      onBlur={() => setPos(null)}
      onKeyDown={e => {
        if (e.key === "Escape") setPos(null);
      }}
    >
      {children}
      {pos && typeof document !== "undefined" && createPortal(
        <div
          role="tooltip"
          className="ch-portal-tooltip"
          style={{
            position: "fixed",
            left: pos.left,
            top: pos.top,
            transform: "translateY(-50%)",
          }}
        >
          {label}
        </div>,
        document.body,
      )}
    </div>
  );
}

export function TaskThreadSidebar({
  hub,
  page,
  collapsed,
  isOverlay,
  connected,
  hasProject,
  creatingMode,
  selectedTaskId,
  search,
  isSearching,
  searchInputRef,
  activeTasks,
  activeLoading,
  activeLoadingMore,
  activeHasMore,
  activeError,
  closedTasks,
  closedTotalCount,
  closedExpanded,
  closedLoading,
  closedLoadingMore,
  closedHasMore,
  closedError,
  inboxCount,
  deployBadgeCount,
  incidentCount,
  userName,
  onSearchChange,
  onSelectTask,
  onNewTask,
  onToggleClosedExpanded,
  onLoadMoreActive,
  onLoadMoreClosed,
  onRefreshTasks,
  onSelectPage,
  onOpenConnection,
  onQuickSwitchAccount,
  onExpandAndSearch,
  onCloseOverlay,
  onTaskUpdated,
  onTaskDeleted,
}: TaskThreadSidebarProps) {
  const { isExpert } = useUxMode();
  const now = useHubTime(30_000);
  const overlayRef = useRef<HTMLElement | null>(null);
  const rowRefs = useRef<Map<string, HTMLButtonElement>>(new Map());
  const menuRef = useRef<HTMLDivElement | null>(null);
  const renameInputRef = useRef<HTMLInputElement | null>(null);

  const [menu, setMenu] = useState<ContextMenuState | null>(null);
  const [renamingTaskId, setRenamingTaskId] = useState<string | null>(null);
  const [renameDraft, setRenameDraft] = useState("");
  const [renameLocalError, setRenameLocalError] = useState("");
  const [cancelTarget, setCancelTarget] = useState<TaskSummaryItem | null>(null);
  const [cancelReason, setCancelReason] = useState("");
  const [deleteTarget, setDeleteTarget] = useState<TaskSummaryItem | null>(null);

  const pinAction = useCommandAction(hub);
  const renameAction = useCommandAction(hub);
  const quickAction = useCommandAction(hub);
  const cancelAction = useCommandAction(hub);
  const deleteAction = useCommandAction(hub);

  const overlayActive = isOverlay && !collapsed;
  const overlayLayerId = useOverlayLayer(overlayActive, onCloseOverlay);
  useFocusTrap(overlayActive, overlayRef, overlayLayerId);
  const overlayBackdrop = useBackdropGuard(onCloseOverlay, overlayActive);

  useEffect(() => {
    if (!renamingTaskId) return;
    const input = renameInputRef.current;
    if (!input) return;
    input.focus();
    input.select();
  }, [renamingTaskId]);

  useEffect(() => {
    if (!connected || !hasProject) {
      setRenamingTaskId(null);
      setRenameDraft("");
      setRenameLocalError("");
      renameAction.clearError();
    }
  }, [connected, hasProject, renameAction.clearError]);

  useEffect(() => {
    if (!menu) return;
    const onPointer = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenu(null);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setMenu(null);
    };
    const onScroll = () => setMenu(null);
    window.addEventListener("mousedown", onPointer);
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onScroll, true);
    return () => {
      window.removeEventListener("mousedown", onPointer);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onScroll, true);
    };
  }, [menu]);

  const showClosedList = isSearching || closedExpanded;
  const visibleOrderedTasks = useMemo(
    () => (showClosedList ? [...activeTasks, ...closedTasks] : [...activeTasks]),
    [activeTasks, closedTasks, showClosedList],
  );

  const navItems: SidebarNavItem[] = useMemo(() => [
    {
      key: "inbox",
      label: "工作台",
      hint: isExpert ? "交付总览、待办与同步诊断" : "待处理事项与交付主干进度",
      icon: IconInbox,
      badge: inboxCount > 0 ? inboxCount : undefined,
      badgeTone: incidentCount > 0 ? "danger" : "warn",
      requiresConnection: true,
    },
    {
      key: "files",
      label: "文件",
      hint: "浏览、预览、编辑与上传下载项目代码文件",
      icon: IconFolder,
      requiresConnection: true,
    },
    {
      key: "deploy",
      label: "发布与环境",
      hint: "发布环境、版本库与服务器节点",
      icon: IconRocket,
      badge: deployBadgeCount > 0 ? deployBadgeCount : undefined,
      badgeTone: "warn",
      requiresConnection: true,
    },
    {
      key: "incidents",
      label: "故障",
      hint: "线上异常排查、重启与自动修复",
      icon: IconShieldAlert,
      badge: incidentCount > 0 ? incidentCount : undefined,
      badgeTone: "danger",
      requiresConnection: true,
    },
    {
      key: "settings",
      label: "设置",
      hint: "项目设置、代码仓库、成员、模型与连接",
      icon: IconSettings,
      requiresConnection: false,
    },
  ], [isExpert, inboxCount, incidentCount, deployBadgeCount]);

  const focusAndSelectIndex = (idx: number) => {
    const target = visibleOrderedTasks[idx];
    if (!target) return;
    onSelectTask(target.task_id);
    const btn = rowRefs.current.get(target.task_id);
    btn?.focus({ preventScroll: true });
    btn?.scrollIntoView({ block: "nearest" });
  };

  const handleSearchKeyDown = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing || e.key !== "ArrowDown" || visibleOrderedTasks.length === 0) return;
    e.preventDefault();
    const currentIdx = search.trim()
      ? -1
      : visibleOrderedTasks.findIndex(item => item.task_id === selectedTaskId);
    focusAndSelectIndex(currentIdx >= 0 ? currentIdx : 0);
  };

  const handleRowKeyDown = (e: ReactKeyboardEvent<HTMLButtonElement>, taskId: string) => {
    const idx = visibleOrderedTasks.findIndex(item => item.task_id === taskId);
    if (idx < 0 || visibleOrderedTasks.length === 0) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      focusAndSelectIndex(Math.min(visibleOrderedTasks.length - 1, idx + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      focusAndSelectIndex(Math.max(0, idx - 1));
    } else if (e.key === "Home") {
      e.preventDefault();
      focusAndSelectIndex(0);
    } else if (e.key === "End") {
      e.preventDefault();
      focusAndSelectIndex(visibleOrderedTasks.length - 1);
    }
  };

  const openMenuAt = (task: TaskSummaryItem, clientX: number, clientY: number) => {
    const isTerminal = task.state === "completed" || task.state === "cancelled";
    const menuWidth = 172;
    const menuHeight = isTerminal ? 148 : 224;
    const vw = typeof window !== "undefined" ? window.innerWidth : 1280;
    const vh = typeof window !== "undefined" ? window.innerHeight : 800;
    const left = Math.min(Math.max(8, clientX), Math.max(8, vw - menuWidth - 8));
    const top = Math.min(Math.max(8, clientY), Math.max(8, vh - menuHeight - 8));
    setMenu({ task, left, top });
  };

  const handleRowContextMenu = (e: ReactMouseEvent<HTMLElement>, task: TaskSummaryItem) => {
    if (renamingTaskId === task.task_id) return;
    e.preventDefault();
    openMenuAt(task, e.clientX, e.clientY);
  };

  const handleRowMoreClick = (e: ReactMouseEvent<HTMLButtonElement>, task: TaskSummaryItem) => {
    e.stopPropagation();
    if (menu?.task.task_id === task.task_id) {
      setMenu(null);
      return;
    }
    const rect = e.currentTarget.getBoundingClientRect();
    openMenuAt(task, rect.right - 164, rect.bottom + 4);
  };

  const runTogglePin = async (task: TaskSummaryItem) => {
    setMenu(null);
    const nextPinned = !Boolean(task.pinned);
    const outcome = await pinAction.run(
      taskPath(task.task_id),
      { expected_version: task.version, pinned: nextPinned },
      "PATCH",
      {
        actionKey: `pin:${task.task_id}`,
        lockKey: `task:${task.task_id}:metadata`,
        suppressErrorToast: false,
      },
    );
    if (outcome.ok) {
      const nextVersion = typeof outcome.receipt?.result.version === "number"
        ? outcome.receipt.result.version
        : task.version + 1;
      onTaskUpdated?.({
        ...task,
        pinned: nextPinned,
        pinned_at: nextPinned ? new Date(now).toISOString() : null,
        version: nextVersion,
      });
      onRefreshTasks();
    }
  };

  const startRename = (task: TaskSummaryItem) => {
    setMenu(null);
    renameAction.clearError();
    setRenameLocalError("");
    setRenamingTaskId(task.task_id);
    setRenameDraft(task.title);
  };

  const cancelRename = () => {
    if (renameAction.running) return;
    renameAction.clearError();
    setRenameLocalError("");
    setRenamingTaskId(null);
    setRenameDraft("");
  };

  const submitRename = async (task: TaskSummaryItem) => {
    if (renameAction.running) return;
    const nextTitle = renameDraft.trim();
    if (!nextTitle) {
      renameAction.clearError();
      setRenameLocalError("标题不能为空");
      renameInputRef.current?.focus();
      return;
    }
    if (nextTitle === task.title.trim()) {
      cancelRename();
      return;
    }
    setRenameLocalError("");
    const outcome = await renameAction.run(
      taskPath(task.task_id),
      { expected_version: task.version, title: nextTitle },
      "PATCH",
      {
        actionKey: `rename:${task.task_id}`,
        lockKey: `task:${task.task_id}:metadata`,
      },
    );
    if (outcome.ok) {
      const nextVersion = typeof outcome.receipt?.result.version === "number"
        ? outcome.receipt.result.version
        : task.version + 1;
      setRenamingTaskId(null);
      setRenameDraft("");
      setRenameLocalError("");
      onTaskUpdated?.({
        ...task,
        title: nextTitle,
        version: nextVersion,
      });
      onRefreshTasks();
    } else {
      const serverMsg = typeof outcome.receipt?.result?.message === "string"
        ? outcome.receipt.result.message.trim()
        : "";
      if (serverMsg) renameAction.setError(serverMsg);
      renameInputRef.current?.focus();
    }
  };

  const runQuickToggle = async (task: TaskSummaryItem) => {
    setMenu(null);
    const body = {
      expected_version: task.version,
      expected_control_revision: task.control_revision,
      expected_input_validity_revision: task.input_validity_revision,
    };
    const action = task.state === "draft" ? "start" : task.state === "paused" ? "resume" : "pause";
    const outcome = await quickAction.run(`${taskPath(task.task_id)}/${action}`, body, "POST", {
      actionKey: `${action}:${task.task_id}`,
      lockKey: `task:${task.task_id}:${action === "start" ? "start" : "toggle"}`,
    });
    if (outcome.ok) onRefreshTasks();
  };

  const submitCancel = async () => {
    if (!cancelTarget) return;
    const outcome = await cancelAction.run(
      `${taskPath(cancelTarget.task_id)}/cancel`,
      {
        expected_version: cancelTarget.version,
        expected_control_revision: cancelTarget.control_revision,
        cancel_reason: cancelReason.trim() || "用户主动取消",
      },
      "POST",
      { actionKey: "cancel", lockKey: `task:${cancelTarget.task_id}:cancel` },
    );
    if (outcome.ok) {
      setCancelTarget(null);
      setCancelReason("");
      onRefreshTasks();
    }
  };

  const submitDelete = async () => {
    if (!deleteTarget) return;
    const deletedId = deleteTarget.task_id;
    const outcome = await deleteAction.run(
      `${taskPath(deletedId)}/delete`,
      {
        expected_version: deleteTarget.version,
        expected_control_revision: deleteTarget.control_revision,
        expected_input_validity_revision: deleteTarget.input_validity_revision,
      },
      "POST",
      { actionKey: "delete", lockKey: `task:${deletedId}:delete` },
    );
    if (outcome.ok) {
      if (renamingTaskId === deletedId) {
        setRenamingTaskId(null);
        setRenameDraft("");
        setRenameLocalError("");
        renameAction.clearError();
      }
      setDeleteTarget(null);
      onTaskDeleted?.(deletedId);
      onRefreshTasks();
    }
  };

  const canCreate = connected && hasProject && hub.can("task.command");
  const createDisabledReason = !connected
    ? "请先连接 Hub"
    : !hasProject
      ? "请先选择或新建项目"
      : hub.whyCannot("task.command");

  const renderTaskRow = (task: TaskSummaryItem, isClosed: boolean) => {
    const isSelected = page === "tasks" && !creatingMode && selectedTaskId === task.task_id;
    const isPinned = Boolean(task.pinned);
    const isRenaming = renamingTaskId === task.task_id;
    const renameSubmitting = isRenaming && renameAction.isRunning(`rename:${task.task_id}`);
    const renameErrorText = isRenaming
      ? (renameLocalError || (renameAction.error ? formatMetadataError(renameAction.error) : ""))
      : "";
    const dot = getTaskDotStyle(task);
    const secondary = getTaskSecondaryLabel(task);
    const hasDiff = task.changed_files_count > 0 || task.lines_added > 0 || task.lines_removed > 0;
    const hasSubagents = task.subagent_count > 0;
    const activeSubagents = task.active_subagent_count > 0;
    const relTime = formatShortRelative(task.updated_at || task.created_at, now);
    const isMenuOpen = menu?.task.task_id === task.task_id;
    const rowClassName = `ch-ws-task-row${isSelected ? " selected" : ""}${isClosed ? " is-closed" : ""}${isPinned ? " is-pinned" : ""}${isRenaming ? " is-editing" : ""}`;

    const line2Content = (
      <div className="ch-ws-task-line2">
        <span className={`ch-ws-task-status-label ${secondary.tone}`}>{secondary.text}</span>
        <span className="ch-ws-task-stats">
          {hasDiff && (
            <span title={`${task.changed_files_count} 个文件改动`}>
              <span className="ch-ws-diff-add">+{task.lines_added}</span>{" "}
              <span className="ch-ws-diff-del">-{task.lines_removed}</span>
            </span>
          )}
          {hasSubagents && (
            <span
              className={`ch-ws-subagent-pill${activeSubagents ? " active" : ""}`}
              title={activeSubagents
                ? `${task.active_subagent_count} 个运行中 / 共 ${task.subagent_count} 个子 Agent`
                : `共 ${task.subagent_count} 个子 Agent`}
            >
              {activeSubagents && <span className="ch-ws-dot subagent pulse" style={{ width: 6, height: 6 }} aria-hidden="true" />}
              <IconBot size={14} />
              <span>{activeSubagents ? `${task.active_subagent_count} 运行` : task.subagent_count}</span>
            </span>
          )}
        </span>
      </div>
    );

    if (isRenaming) {
      return (
        <div
          key={task.task_id}
          className={`ch-ws-task-row-wrap is-editing${isMenuOpen ? " menu-open" : ""}`}
          onContextMenu={e => handleRowContextMenu(e, task)}
        >
          <div className={rowClassName}>
            <div className="ch-ws-task-line1 is-editing">
              <span className={`ch-ws-dot ${dot.tone}${dot.pulse ? " pulse" : ""}`} aria-hidden="true" />
              <input
                ref={renameInputRef}
                type="text"
                className="ch-ws-task-rename-input"
                aria-label="编辑任务标题"
                maxLength={160}
                disabled={renameSubmitting}
                value={renameDraft}
                onChange={e => {
                  setRenameDraft(e.target.value);
                  if (renameLocalError) setRenameLocalError("");
                  if (renameAction.error) renameAction.clearError();
                }}
                onKeyDown={e => {
                  if (e.nativeEvent.isComposing) return;
                  if (e.key === "Enter") {
                    e.preventDefault();
                    void submitRename(task);
                  } else if (e.key === "Escape") {
                    e.preventDefault();
                    e.stopPropagation();
                    e.nativeEvent.stopImmediatePropagation?.();
                    cancelRename();
                  }
                }}
              />
              <span className="ch-ws-task-rename-actions">
                <button
                  type="button"
                  className="ch-ws-task-rename-btn confirm"
                  aria-label="保存标题"
                  title="保存 (Enter)"
                  disabled={renameSubmitting}
                  onClick={() => { void submitRename(task); }}
                >
                  <IconCheck size={14} />
                </button>
                <button
                  type="button"
                  className="ch-ws-task-rename-btn"
                  aria-label="取消修改标题"
                  title="取消 (Esc)"
                  disabled={renameSubmitting}
                  onClick={cancelRename}
                >
                  <IconClose size={14} />
                </button>
              </span>
            </div>
            {line2Content}
          </div>
          {renameErrorText && (
            <div className="ch-ws-task-rename-error" role="alert">
              {renameErrorText}
            </div>
          )}
        </div>
      );
    }

    return (
      <div
        key={task.task_id}
        className={`ch-ws-task-row-wrap${isMenuOpen ? " menu-open" : ""}`}
        onContextMenu={e => handleRowContextMenu(e, task)}
      >
        <button
          ref={el => {
            if (el) rowRefs.current.set(task.task_id, el);
            else rowRefs.current.delete(task.task_id);
          }}
          type="button"
          className={rowClassName}
          title={task.attention ? `${task.title} · ${task.attention.summary}` : task.title}
          aria-current={isSelected ? "true" : undefined}
          onClick={() => {
            onSelectTask(task.task_id);
            if (isOverlay) onCloseOverlay();
          }}
          onKeyDown={e => handleRowKeyDown(e, task.task_id)}
        >
          <div className="ch-ws-task-line1">
            <span className={`ch-ws-dot ${dot.tone}${dot.pulse ? " pulse" : ""}`} aria-hidden="true" />
            <span className="ch-ws-task-title">{task.title}</span>
            {isPinned && (
              <span className="ch-ws-task-pin" aria-label="已置顶" title="已置顶">
                <IconPin size={14} filled />
              </span>
            )}
            {relTime && <span className="ch-ws-task-time">{relTime}</span>}
          </div>
          {line2Content}
        </button>

        <button
          type="button"
          className="ch-ws-task-more-btn"
          aria-label={`更多操作：${task.title}`}
          title="快捷操作"
          onClick={e => handleRowMoreClick(e, task)}
        >
          <IconMore size={14} />
        </button>
      </div>
    );
  };

  const expandedContent = (
    <>
      <div className="ch-ws-sidebar-brand">
        <div className="ch-ws-sidebar-brand-main">
          <span className="ch-brand-mark" aria-hidden="true">云</span>
          <div className="ch-brand-text">
            <span className="ch-brand-name">CloudHelm</span>
            <span className="ch-brand-sub">{isExpert ? "专家运维" : "对话工作台"}</span>
          </div>
        </div>
        {isOverlay && (
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            aria-label="收起任务栏"
            onClick={onCloseOverlay}
          >
            <IconClose size={14} />
          </button>
        )}
      </div>

      <div className="ch-ws-sidebar-controls">
        <button
          type="button"
          className={`ch-ws-new-task-btn${page === "tasks" && creatingMode ? " active" : ""}`}
          disabled={!canCreate}
          title={createDisabledReason ?? "新建任务 (Ctrl+N)"}
          onClick={() => {
            onNewTask();
            if (isOverlay) onCloseOverlay();
          }}
        >
          <IconPlus size={14} />
          <span>新建任务</span>
        </button>

        <div className="ch-ws-search-wrap">
          <span className="ch-ws-search-icon" aria-hidden="true">
            <IconSearch size={14} />
          </span>
          <input
            ref={searchInputRef}
            className="ch-ws-search-input"
            aria-label="搜索任务"
            maxLength={80}
            disabled={!connected || !hasProject}
            value={search}
            onChange={e => onSearchChange(e.target.value)}
            onKeyDown={handleSearchKeyDown}
            placeholder="搜索任务标题或 ID (Ctrl+/)"
          />
          {search && (
            <button
              type="button"
              className="ch-ws-search-clear"
              aria-label="清空搜索"
              onClick={() => onSearchChange("")}
            >
              <IconClose size={14} />
            </button>
          )}
        </div>
      </div>

      <div className="ch-ws-task-scroll" role="region" aria-label="任务列表">
        {!connected || !hasProject ? (
          <div className="ch-ws-sidebar-empty">
            <span>{!connected ? "连接 Hub 后展示项目任务" : "请先在顶部选择或新建项目"}</span>
          </div>
        ) : (
          <>
            {activeError && (
              <ErrorNotice
                code={activeError}
                prefix="读取任务失败"
                action={<button type="button" className="ch-btn ch-btn-xs" onClick={onRefreshTasks}>重试</button>}
              />
            )}

            <div className="ch-ws-group">
              <div className="ch-ws-group-header">
                <span>{isSearching ? "进行中 / 待输入" : "进行中"}</span>
                <span className="ch-ws-group-count">{activeTasks.length}</span>
              </div>

              {activeLoading && activeTasks.length === 0 ? (
                <div className="ch-ws-sidebar-empty">正在加载任务…</div>
              ) : activeTasks.length === 0 ? (
                <div className="ch-ws-sidebar-empty">
                  <span>{isSearching ? "没有匹配的进行中任务" : "暂无进行中任务"}</span>
                  {isSearching && (
                    <button type="button" className="ch-btn ch-btn-xs" onClick={() => onSearchChange("")}>
                      清除搜索条件
                    </button>
                  )}
                </div>
              ) : (
                <>
                  {activeTasks.map(task => renderTaskRow(task, false))}
                  {activeHasMore && (
                    <button
                      type="button"
                      className="ch-btn ch-btn-xs ch-ws-load-more-btn"
                      disabled={activeLoadingMore}
                      onClick={onLoadMoreActive}
                    >
                      {activeLoadingMore ? "加载中…" : "加载更多"}
                    </button>
                  )}
                </>
              )}
            </div>

            <div className="ch-ws-group">
              {isSearching ? (
                <div className="ch-ws-group-header">
                  <span>已收尾</span>
                  <span className="ch-ws-group-count">{closedTasks.length}</span>
                </div>
              ) : (
                <button
                  type="button"
                  className="ch-ws-group-toggle"
                  aria-expanded={closedExpanded}
                  onClick={onToggleClosedExpanded}
                >
                  <span className="ch-ws-group-toggle-left">
                    <span className={`ch-ws-group-chevron${closedExpanded ? " open" : ""}`} aria-hidden="true">
                      <IconChevronRight size={14} />
                    </span>
                    <span>已收尾（{closedTotalCount}）</span>
                  </span>
                </button>
              )}

              {showClosedList && (
                <>
                  {closedError && (
                    <ErrorNotice
                      code={closedError}
                      prefix="读取已收尾任务失败"
                      action={<button type="button" className="ch-btn ch-btn-xs" onClick={onRefreshTasks}>重试</button>}
                    />
                  )}
                  {closedLoading && closedTasks.length === 0 ? (
                    <div className="ch-ws-sidebar-empty">正在加载已收尾任务…</div>
                  ) : closedTasks.length === 0 ? (
                    <div className="ch-ws-sidebar-empty">
                      <span>{isSearching ? "没有匹配的已收尾任务" : "暂无已收尾任务"}</span>
                    </div>
                  ) : (
                    <>
                      {closedTasks.map(task => renderTaskRow(task, true))}
                      {closedHasMore && (
                        <button
                          type="button"
                          className="ch-btn ch-btn-xs ch-ws-load-more-btn"
                          disabled={closedLoadingMore}
                          onClick={onLoadMoreClosed}
                        >
                          {closedLoadingMore ? "加载中…" : "加载更多"}
                        </button>
                      )}
                    </>
                  )}
                </>
              )}
            </div>
          </>
        )}
      </div>

      <div className="ch-ws-sidebar-bottom">
        <nav className="ch-ws-nav-list" aria-label="功能模块导航">
          {navItems.map(item => {
            const Icon = item.icon;
            const disabled = !connected && item.requiresConnection;
            return (
              <button
                key={item.key}
                type="button"
                className="ch-ws-nav-item"
                disabled={disabled}
                aria-current={page === item.key ? "page" : undefined}
                title={disabled ? `${item.label}（请先连接 Hub）` : item.hint}
                onClick={() => {
                  onSelectPage(item.key);
                  if (isOverlay) onCloseOverlay();
                }}
              >
                <Icon size={16} />
                <span className="ch-nav-item-label">{item.label}</span>
                {connected && item.badge !== undefined && (
                  <span className={`ch-nav-badge ${item.badgeTone ?? ""}`}>
                    {item.badge}
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        <div className="ch-ws-user-row">
          <AccountQuickMenu
            hub={hub}
            userName={userName}
            collapsed={false}
            isOverlay={isOverlay}
            onOpenConnection={onOpenConnection}
            onQuickSwitchAccount={onQuickSwitchAccount}
            onCloseOverlay={onCloseOverlay}
          />
        </div>
      </div>
    </>
  );

  const collapsedContent = (
    <>
      <div className="ch-ws-sidebar-brand">
        <CollapsedIconTooltip label="CloudHelm 对话工作台">
          <span className="ch-brand-mark" aria-hidden="true">云</span>
        </CollapsedIconTooltip>
      </div>

      <div className="ch-ws-collapsed-body">
        <CollapsedIconTooltip label={createDisabledReason ?? "新建任务 (Ctrl+N)"}>
          <button
            type="button"
            className={`ch-ws-icon-btn primary${page === "tasks" && creatingMode ? " active" : ""}`}
            aria-label="新建任务"
            disabled={!canCreate}
            onClick={onNewTask}
          >
            <IconPlus size={16} />
          </button>
        </CollapsedIconTooltip>

        <CollapsedIconTooltip label="搜索任务 (Ctrl+/)">
          <button
            type="button"
            className="ch-ws-icon-btn"
            aria-label="搜索任务"
            disabled={!connected || !hasProject}
            onClick={onExpandAndSearch}
          >
            <IconSearch size={16} />
          </button>
        </CollapsedIconTooltip>

        <CollapsedIconTooltip label="任务对话工作台">
          <button
            type="button"
            className={`ch-ws-icon-btn${page === "tasks" && !creatingMode ? " active" : ""}`}
            aria-label="任务对话工作台"
            disabled={!connected}
            onClick={() => onSelectPage("tasks")}
          >
            <IconTasks size={16} />
          </button>
        </CollapsedIconTooltip>

        <div className="ch-ws-collapsed-sep" aria-hidden="true" />

        {navItems.map(item => {
          const Icon = item.icon;
          const disabled = !connected && item.requiresConnection;
          const tip = disabled
            ? `${item.label}（请先连接 Hub）`
            : item.badge
              ? `${item.label}（${item.badge} 项待处理）`
              : item.label;
          return (
            <CollapsedIconTooltip key={item.key} label={tip}>
              <button
                type="button"
                className="ch-ws-icon-btn"
                aria-label={item.label}
                aria-current={page === item.key ? "page" : undefined}
                disabled={disabled}
                onClick={() => onSelectPage(item.key)}
              >
                <Icon size={16} />
                {connected && item.badge !== undefined && (
                  <span className={`ch-ws-icon-dot-badge ${item.badgeTone ?? ""}`} aria-hidden="true" />
                )}
              </button>
            </CollapsedIconTooltip>
          );
        })}

        <div className="ch-ws-collapsed-footer">
          <CollapsedIconTooltip label={userName ? `当前账号：${userName}（连接与账号）` : "连接 Hub"}>
            <AccountQuickMenu
              hub={hub}
              userName={userName}
              collapsed
              isOverlay={isOverlay}
              onOpenConnection={onOpenConnection}
              onQuickSwitchAccount={onQuickSwitchAccount}
              onCloseOverlay={onCloseOverlay}
            />
          </CollapsedIconTooltip>
        </div>
      </div>
    </>
  );

  const renderContextMenu = () => {
    if (!menu || typeof document === "undefined") return null;
    const t = menu.task;
    const isTerminal = t.state === "completed" || t.state === "cancelled";
    const canEditMeta = hub.can("task.command");
    const pinBusy = pinAction.isRunning(`pin:${t.task_id}`);
    const canToggle = !isTerminal && !t.cancellation && hub.can("task.command");
    const canCancel = !isTerminal && !t.cancellation && hub.can("task.cancel");
    const canDelete = hub.can("task.command");
    const toggleLabel = t.state === "draft" ? "启动任务" : t.state === "paused" ? "继续推进" : "暂停任务";

    return createPortal(
      <div
        ref={menuRef}
        className="ch-ws-context-menu"
        role="menu"
        aria-label={`任务快捷操作：${t.title}`}
        style={{ left: menu.left, top: menu.top }}
      >
        <button
          type="button"
          role="menuitem"
          className="ch-menu-item"
          disabled={!canEditMeta || pinBusy}
          onClick={() => { void runTogglePin(t); }}
        >
          <IconPin size={14} filled={Boolean(t.pinned)} />
          <span>{t.pinned ? "取消置顶" : "置顶任务"}</span>
        </button>
        <button
          type="button"
          role="menuitem"
          className="ch-menu-item"
          disabled={!canEditMeta}
          onClick={() => startRename(t)}
        >
          <IconEdit size={14} />
          <span>修改标题</span>
        </button>
        <div className="ch-menu-sep" />
        {!isTerminal && (
          <button
            type="button"
            role="menuitem"
            className="ch-menu-item"
            disabled={!canToggle}
            onClick={() => { void runQuickToggle(t); }}
          >
            {t.state === "paused" || t.state === "draft" ? <IconPlay size={14} /> : <IconPause size={14} />}
            <span>{toggleLabel}</span>
          </button>
        )}
        {!isTerminal && (
          <button
            type="button"
            role="menuitem"
            className="ch-menu-item"
            disabled={!canCancel}
            onClick={() => {
              setMenu(null);
              cancelAction.clearError();
              setCancelReason("");
              setCancelTarget(t);
            }}
          >
            <IconStop size={14} />
            <span>取消任务…</span>
          </button>
        )}
        {!isTerminal && <div className="ch-menu-sep" />}
        <button
          type="button"
          role="menuitem"
          className="ch-menu-item danger"
          disabled={!canDelete}
          onClick={() => {
            setMenu(null);
            deleteAction.clearError();
            setDeleteTarget(t);
          }}
        >
          <IconTrash size={14} />
          <span>删除任务…</span>
        </button>
      </div>,
      document.body,
    );
  };

  return (
    <>
      {collapsed ? (
        <aside className="ch-ws-sidebar is-collapsed" aria-label="任务与导航">
          {collapsedContent}
        </aside>
      ) : isOverlay ? (
        <>
          <div
            className="ch-ws-overlay-backdrop"
            aria-hidden="true"
            onMouseDown={overlayBackdrop.onMouseDown}
            onMouseUp={overlayBackdrop.onMouseUp}
          />
          <aside
            ref={overlayRef}
            tabIndex={-1}
            className="ch-ws-sidebar is-overlay"
            aria-label="任务与导航"
          >
            {expandedContent}
          </aside>
        </>
      ) : (
        <ResizablePane
          as="aside"
          className="ch-ws-sidebar"
          ariaLabel="任务与导航"
          storageKey="cloudhelm-sidebar-width"
          defaultWidth={268}
          minWidth={220}
          maxWidth={360}
          side="right"
        >
          {expandedContent}
        </ResizablePane>
      )}

      {renderContextMenu()}

      <ConfirmDialog
        open={Boolean(cancelTarget)}
        title="确认取消此任务？"
        confirmLabel="确认取消"
        busy={cancelAction.isRunning("cancel")}
        description={
          <div className="ch-form-stack">
            <p className="ch-muted">
              任务 <strong>{cancelTarget?.title}</strong> 进行中的步骤会停止，已改动的代码会保留。
            </p>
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
            setCancelTarget(null);
          }
        }}
        onConfirm={() => { void submitCancel(); }}
      />

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="确认删除此任务？"
        confirmLabel="确认删除"
        busy={deleteAction.isRunning("delete")}
        description={
          <div className="ch-form-stack">
            <p className="ch-muted">
              确定删除任务 <strong>{deleteTarget?.title}</strong>？删除后无法恢复。
            </p>
            {deleteAction.error && <ErrorNotice code={deleteAction.error} prefix="删除任务失败" />}
          </div>
        }
        onCancel={() => {
          if (!deleteAction.isRunning("delete")) {
            deleteAction.clearError();
            setDeleteTarget(null);
          }
        }}
        onConfirm={() => { void submitDelete(); }}
      />
    </>
  );
}
