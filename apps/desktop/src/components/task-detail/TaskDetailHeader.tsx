import type { RefObject } from "react";
import type { AppNavigation } from "../../lib/navigation";
import { TASK_STAGE_LABELS } from "../../lib/status";
import type { Task } from "../../types";
import type { Hub } from "../../useHub";
import { IconClose, IconCode, IconFolder, IconMore, IconPlay, IconRefresh, IconTrash } from "../Icons";
import { ActionButton, IdChip, StatusBadge } from "../Primitives";
import type { MainTab, TestSubTab } from "./taskBlockers";

export function TaskDetailHeader({
  hub,
  task,
  nav,
  isExpert,
  activeTab,
  setActiveTab,
  setTestSubTab,
  needsHumanTest,
  hasRunningAgent,
  hasHumanOwnedHandoff,
  diffDisabledReason,
  takeoverDisabledReason,
  startLock,
  toggleLock,
  cancelLock,
  deleteLock,
  starting,
  toggling,
  cancelling,
  deleting,
  menuOpen,
  setMenuOpen,
  menuRef,
  onOpenDiff,
  onOpenTakeover,
  onStart,
  onPauseOrResume,
  onReload,
  onOpenCancel,
  onOpenDelete,
}: {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  isExpert: boolean;
  activeTab: MainTab;
  setActiveTab: (tab: MainTab) => void;
  setTestSubTab: (sub: TestSubTab) => void;
  needsHumanTest: boolean;
  hasRunningAgent: boolean;
  hasHumanOwnedHandoff: boolean;
  diffDisabledReason?: string;
  takeoverDisabledReason?: string;
  startLock: string;
  toggleLock: string;
  cancelLock: string;
  deleteLock: string;
  starting: boolean;
  toggling: boolean;
  cancelling: boolean;
  deleting: boolean;
  menuOpen: boolean;
  setMenuOpen: (next: boolean | ((prev: boolean) => boolean)) => void;
  menuRef: RefObject<HTMLDivElement | null>;
  onOpenDiff: () => void;
  onOpenTakeover: () => void;
  onStart: () => void;
  onPauseOrResume: () => void;
  onReload: () => void;
  onOpenCancel: () => void;
  onOpenDelete: () => void;
}) {
  const closed = task.ordinary_progress_closed || !!task.cancellation;
  const paused = task.state === "paused";
  const currentStatus = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const isCancelledOrFailed = task.state === "cancelled" || task.state === "failed";
  const badgeValue = isCancelledOrFailed
    ? task.state
    : currentStatus === "needs_attention"
      ? "blocked"
      : currentStatus === "done"
        ? task.state
        : "running";
  const badgeLabel = task.state === "cancelled"
    ? "已取消"
    : task.state === "failed"
      ? "执行失败"
      : (TASK_STAGE_LABELS[currentStatus] ?? currentStatus);

  const cancelDisabledReason = hub.whyCannot("task.cancel", cancelLock)
    ?? (task.cancellation ? "已提交取消，等待后台停止" : undefined);
  const deleteDisabledReason = hub.whyCannot("task.cancel", deleteLock);

  return (
    <div className="ch-detail-header">
      <div className="ch-detail-title-bar">
        <div className="ch-detail-heading">
          <h2 className="ch-detail-title">
            <span>{task.declaration.title}</span>
            <StatusBadge value={badgeValue} domain="task" label={badgeLabel} />
            <span className="ch-code-tag">{task.collaboration_mode === "multi" ? "多 Agent 协作" : "单开发"}</span>
          </h2>
          <div className="ch-detail-subtitle">
            <IdChip value={task.task_id} label="任务" />
            {task.delivery_id && (
              <IdChip value={task.delivery_id} label="交付" onClick={() => nav.openDelivery(task.delivery_id!)} />
            )}
            {isExpert && (
              <span className="ch-muted ch-mono">
                v{task.version} · 控制 r{task.control_revision} · 输入 r{task.input_validity_revision}
              </span>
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
                onClick={onOpenDiff}
              >
                <IconCode size={12} />
                <span>查看代码改动</span>
              </ActionButton>
              <ActionButton
                size="sm"
                disabled={Boolean(takeoverDisabledReason)}
                disabledReason={takeoverDisabledReason}
                onClick={onOpenTakeover}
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
              onClick={onStart}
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
              onClick={onPauseOrResume}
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
                  onClick={() => { setMenuOpen(false); onReload(); }}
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
                    onClick={() => { setMenuOpen(false); onOpenCancel(); }}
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
                  onClick={() => { setMenuOpen(false); onOpenDelete(); }}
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
  );
}
