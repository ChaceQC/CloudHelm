import { useEffect, useState } from "react";
import { AgentPanel, useAgentProgress, type AgentTarget } from "./AgentPanel";
import { taskPath } from "./api";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { IconChevronDown, IconPlay, IconRefresh, IconTasks, IconTrash } from "./components/Icons";
import { MergeTaskProgress } from "./components/MergeTaskProgress";
import { ActionButton, Callout, EmptyState, IdChip, JsonDrawer, KeyValueGrid, SegmentedControl, StatusBadge, TimeText } from "./components/Primitives";
import { TaskAutoSummary } from "./components/TaskAutoSummary";
import { TaskResources } from "./components/TaskResources";
import { WorkItemAcceptModal } from "./components/WorkItemAcceptModal";
import { HumanTestPanel } from "./HumanTestPanel";
import type { AppNavigation, TaskDiffIntent, TaskTab, VerificationJumpTarget } from "./lib/navigation";
import { buildOperationJump } from "./lib/navigation";
import { explainCode, TASK_STAGE_LABELS } from "./lib/status";
import type { Json, Task, WorkItem } from "./types";
import type { Hub } from "./useHub";
import { VerificationPanel } from "./VerificationPanel";

export type { TaskTab };
type DrawerSection = "agent" | "verification" | "human_test" | "advanced";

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
  const [drawerOpen, setDrawerOpen] = useState(() => Boolean(tabIntent && tabIntent.tab !== "overview"));
  const [drawerSection, setDrawerSection] = useState<DrawerSection>(() =>
    tabIntent && tabIntent.tab !== "overview" ? tabIntent.tab : "agent",
  );
  const [agentTarget, setAgentTarget] = useState<AgentTarget | null>(null);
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
    if (tabIntent.tab !== "overview") {
      setDrawerSection(tabIntent.tab);
      setDrawerOpen(true);
    }
  }, [tabIntent?.nonce]);

  if (!task) {
    return (
      <div className="ch-detail-pane">
        <EmptyState
          icon={<IconTasks size={20} />}
          title="选择一条需求查看进度"
          description="在左侧选择任务，或点击「新建需求」输入标题和目标，后台会自动完成开发、验收和合入。"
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
  const cancellation = task.cancellation as Json | null;
  const stage = task.stage ?? (task.state === "completed" ? "done" : "developing");
  const needsHumanTestInline = task.attention?.kind === "human_test";

  const openDrawer = (section: DrawerSection) => {
    setDrawerSection(section);
    setDrawerOpen(true);
  };

  const pauseOrResume = () => {
    void hub.command(`${taskPath(task.task_id)}/${paused ? "resume" : "pause"}`, version);
  };

  const cancelDisabledReason = hub.whyCannot("task.cancel")
    ?? (task.cancellation ? "已提交取消请求，正在等待停止核对" : undefined);

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header no-tabs">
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
                <span>{paused ? "恢复继续" : "暂停自动推进"}</span>
              </ActionButton>
            )}
            {!closed && (
              <ActionButton
                size="sm"
                disabled={!hub.can("task.cancel")}
                disabledReason={cancelDisabledReason}
                onClick={() => { setCancelReason(""); setConfirmCancel(true); }}
              >
                取消任务
              </ActionButton>
            )}
            <ActionButton
              size="sm"
              disabled={!hub.identity}
              onClick={() => { void hub.refresh(); }}
            >
              <IconRefresh size={12} />
              <span>刷新</span>
            </ActionButton>
            <ActionButton
              size="sm"
              variant="danger"
              disabled={!hub.can("task.cancel") || deleting}
              disabledReason={hub.whyCannot("task.cancel")}
              onClick={() => setConfirmDelete(true)}
            >
              <IconTrash size={12} />
              <span>删除</span>
            </ActionButton>
          </div>
        </div>
      </div>

      <div className="ch-detail-scroll">
        <TaskAutoSummary
          hub={hub}
          task={task}
          agent={agent}
          diffIntent={diffIntent}
          nav={nav}
          onOpenDrawer={openDrawer}
          onResume={pauseOrResume}
        />

        {cancellation && (
          <Callout tone="warn" title="已提交取消请求，正在确认后台操作全部停止">
            <KeyValueGrid
              items={[
                { label: "取消原因", value: String(cancellation.cancel_reason ?? "—") },
                { label: "提交时间", value: <TimeText value={cancellation.cancel_requested_at as string | undefined} /> },
              ]}
            />
          </Callout>
        )}

        {needsHumanTestInline && (
          <section className="ch-card">
            <h3 className="ch-section-title">人工测试（策略要求）</h3>
            <HumanTestPanel hub={hub} task={task} nav={nav} />
          </section>
        )}

        <details
          className="ch-disclosure"
          open={drawerOpen}
          onToggle={e => setDrawerOpen(e.currentTarget.open)}
        >
          <summary>
            <span>执行明细与人工干预（会话、工作区接管、全部报告与底层记录）</span>
            <IconChevronDown size={14} />
          </summary>
          <div className="ch-disclosure-body ch-form-stack">
            <SegmentedControl
              value={drawerSection}
              onChange={setDrawerSection}
              ariaLabel="执行明细分类"
              options={[
                { value: "agent", label: "会话与工作区接管" },
                { value: "verification", label: "全部验收报告" },
                { value: "human_test", label: "人工测试" },
                { value: "advanced", label: "资源与底层排障" },
              ]}
            />

            {drawerSection === "agent" && (
              <AgentPanel hub={hub} task={task} nav={nav} progress={progress} initialTarget={agentTarget} />
            )}
            {drawerSection === "verification" && (
              <VerificationPanel hub={hub} task={task} jumpTarget={verificationIntent} nav={nav} />
            )}
            {drawerSection === "human_test" && (
              <HumanTestPanel hub={hub} task={task} nav={nav} />
            )}
            {drawerSection === "advanced" && (
              <div className="ch-form-stack">
                {task.state !== "draft" && (
                  <MergeTaskProgress hub={hub} task={task} nav={nav} onAccept={setAcceptingItem} />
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
                    核对后台控制状态
                  </ActionButton>
                  <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openMergeQueue(undefined, task.task_id)}>
                    查看合并队列
                  </button>
                </div>

                <JsonDrawer value={task} title="查看任务原始数据 JSON" />
              </div>
            )}
          </div>
        </details>
      </div>

      <ConfirmDialog
        open={confirmCancel}
        title="确认取消此任务？"
        confirmLabel="确认提交取消"
        busy={hub.busy}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              取消后后台会立即停止后续自动步骤，并等待正在运行的操作安全停止（不会自动回滚已有代码）。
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
        confirmLabel="确认删除任务"
        busy={deleting || hub.busy}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              即将删除 <strong>{task.declaration.title}</strong>。如果任务下还有运行中的开发、未销毁的环境，或已经被发布版本引用，系统会拦截并提示原因。
            </p>
          </div>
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
