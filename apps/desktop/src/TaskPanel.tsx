import { useEffect, useRef, useState } from "react";
import { AgentPanel, useAgentProgress, type AgentTarget } from "./AgentPanel";
import { taskPath } from "./api";
import { ConfirmDialog } from "./components/ConfirmDialog";
import {
  IconClose, IconMore, IconPlay, IconRefresh, IconTasks, IconTrash,
} from "./components/Icons";
import { MergeTaskProgress } from "./components/MergeTaskProgress";
import {
  ActionButton, Callout, EmptyState, IdChip, JsonDrawer, SegmentedControl, StatusBadge,
} from "./components/Primitives";
import { TaskAutoSummary } from "./components/TaskAutoSummary";
import { TaskResources } from "./components/TaskResources";
import { WorkItemAcceptModal } from "./components/WorkItemAcceptModal";
import { HumanTestPanel } from "./HumanTestPanel";
import type { AppNavigation, TaskDiffIntent, TaskTab, VerificationJumpTarget } from "./lib/navigation";
import { buildOperationJump } from "./lib/navigation";
import { explainCode, TASK_STAGE_LABELS } from "./lib/status";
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
  task,
  tabIntent,
  diffIntent,
  verificationIntent,
  nav,
}: {
  hub: Hub;
  task?: Task;
  tabIntent?: { tab: TaskTab; nonce: number } | null;
  diffIntent?: TaskDiffIntent | null;
  verificationIntent?: VerificationJumpTarget | null;
  nav: AppNavigation;
}) {
  const [activeTab, setActiveTab] = useState<MainTab>(() => resolveMainTab(tabIntent?.tab));
  const [testSubTab, setTestSubTab] = useState<TestSubTab>(() =>
    tabIntent?.tab === "human_test" ? "human" : "auto",
  );
  const [agentTarget, setAgentTarget] = useState<AgentTarget | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);

  const progress = useAgentProgress(hub, task, !!task && task.state !== "draft");
  const agent = progress.canQuery ? progress.summary.current?.value : undefined;

  const [cancelReason, setCancelReason] = useState("");
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [acceptingItem, setAcceptingItem] = useState<WorkItem | null>(null);

  useEffect(() => {
    if (!tabIntent) return;
    setAgentTarget(null);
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

  if (!task) {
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

  const version = {
    expected_version: task.version,
    expected_control_revision: task.control_revision,
    expected_input_validity_revision: task.input_validity_revision,
  };
  const closed = task.ordinary_progress_closed || !!task.cancellation;
  const paused = task.state === "paused";
  const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const needsHumanTest = task.attention?.kind === "human_test";
  const hasRunningAgent = !!agent?.sessions.some(s =>
    s.runs.some(r => r.state === "running" || r.state === "queued"),
  );

  const jumpTab = (next: TaskTab) => {
    setActiveTab(resolveMainTab(next));
    if (next === "human_test") setTestSubTab("human");
    else if (next === "verification") setTestSubTab("auto");
  };

  const pauseOrResume = () => {
    void hub.command(`${taskPath(task.task_id)}/${paused ? "resume" : "pause"}`, version);
  };

  const cancelDisabledReason = hub.whyCannot("task.cancel")
    ?? (task.cancellation ? "已提交取消，等待后台停止" : undefined);
  const deleteDisabledReason = hub.whyCannot("task.cancel");

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>{task.declaration.title}</span>
              <StatusBadge
                value={stage === "needs_attention" ? "warn" : stage === "done" ? task.state : "running"}
                label={TASK_STAGE_LABELS[stage] ?? stage}
              />
              <span className="ch-code-tag">{task.collaboration_mode === "multi" ? "多 Agent 协作" : "单开发"}</span>
            </h2>
            <div className="ch-detail-subtitle">
              <IdChip value={task.task_id} label="任务" />
              <span className="ch-tabular">v{task.version}</span>
            </div>
          </div>

          <div className="ch-btn-group">
            {task.state === "draft" && !closed && (
              <ActionButton
                variant="primary"
                size="sm"
                disabled={!hub.can("task.command")}
                disabledReason={hub.whyCannot("task.command")}
                onClick={() => { void hub.command(`${taskPath(task.task_id)}/start`, version); }}
              >
                <IconPlay size={12} />
                <span>启动任务</span>
              </ActionButton>
            )}
            {!closed && (task.state === "active" || paused) && (
              <ActionButton
                variant={paused ? "primary" : "default"}
                size="sm"
                disabled={!hub.can("task.command")}
                disabledReason={hub.whyCannot("task.command")}
                onClick={pauseOrResume}
              >
                {paused && <IconPlay size={12} />}
                <span>{paused ? "继续推进" : "暂停"}</span>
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
                    onClick={() => { setMenuOpen(false); void hub.refresh(); }}
                  >
                    <IconRefresh size={13} />
                    <span>刷新状态</span>
                  </button>
                  {!closed && (
                    <button
                      type="button"
                      role="menuitem"
                      className="ch-menu-item"
                      disabled={!hub.can("task.cancel")}
                      title={cancelDisabledReason}
                      onClick={() => {
                        setMenuOpen(false);
                        setCancelReason("");
                        setConfirmCancel(true);
                      }}
                    >
                      <IconClose size={13} />
                      <span>取消任务</span>
                    </button>
                  )}
                  <div className="ch-menu-sep" />
                  <button
                    type="button"
                    role="menuitem"
                    className="ch-menu-item danger"
                    disabled={!hub.can("task.cancel") || deleting}
                    title={deleteDisabledReason}
                    onClick={() => { setMenuOpen(false); setConfirmDelete(true); }}
                  >
                    <IconTrash size={13} />
                    <span>删除任务</span>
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
        {activeTab === "overview" && (
          <TaskAutoSummary
            hub={hub}
            task={task}
            agent={agent}
            diffIntent={diffIntent}
            nav={nav}
            onSwitchTab={jumpTab}
            onResume={pauseOrResume}
          />
        )}

        {activeTab === "agent" && (
          <AgentPanel
            hub={hub}
            task={task}
            nav={nav}
            progress={progress}
            initialTarget={agentTarget}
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

            {hub.snapshot?.available_actions.includes("resource.read") && (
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
                disabled={!hub.can(task.cancellation ? "task.cancel" : "task.command")}
                disabledReason={hub.whyCannot(task.cancellation ? "task.cancel" : "task.command")}
                onClick={() => {
                  void hub.command(`${taskPath(task.task_id)}/reconcile`, {
                    expected_version: task.version,
                    expected_control_revision: task.control_revision,
                    purpose: task.cancellation ? "cancellation" : "completion",
                  });
                }}
              >
                核对后台状态
              </ActionButton>
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openMergeQueue(undefined, task.task_id)}>
                打开合并队列
              </button>
            </div>

            <JsonDrawer value={task} title="查看任务原始 JSON" />
          </div>
        )}
      </div>

      <ConfirmDialog
        open={confirmCancel}
        title="确认取消此任务？"
        confirmLabel="确认取消"
        busy={hub.busy}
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
                onChange={e => setCancelReason(e.target.value)}
                placeholder="例如：需求变更，改用新方案"
              />
            </label>
          </div>
        }
        onCancel={() => setConfirmCancel(false)}
        onConfirm={() => {
          const reason = cancelReason.trim() || "用户主动取消";
          setConfirmCancel(false);
          void hub.command(`${taskPath(task.task_id)}/cancel`, {
            expected_version: task.version,
            expected_control_revision: task.control_revision,
            cancel_reason: reason,
          });
        }}
      />

      <ConfirmDialog
        open={confirmDelete}
        title="确认删除此任务？"
        confirmLabel="确认删除"
        busy={deleting || hub.busy}
        description={
          <p style={{ margin: 0 }}>
            确定删除 <strong>{task.declaration.title}</strong>？删除后无法恢复。
          </p>
        }
        onCancel={() => { if (!deleting) setConfirmDelete(false); }}
        onConfirm={() => {
          setDeleting(true);
          void hub.command(`${taskPath(task.task_id)}/delete`, version).finally(() => {
            setDeleting(false);
            setConfirmDelete(false);
          });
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
