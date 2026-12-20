import { useEffect, useState } from "react";
import { AgentPanel, useAgentProgress, type AgentTarget } from "./AgentPanel";
import { taskPath } from "./api";
import { CompletionReportView } from "./components/CompletionReportView";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { IconAlert, IconCheckCircle, IconChevronDown, IconGitMerge, IconPlay, IconRefresh, IconTasks, IconTrash } from "./components/Icons";
import { MergeTaskProgress } from "./components/MergeTaskProgress";
import { ActionButton, Callout, EmptyState, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { TaskResources } from "./components/TaskResources";
import { WorkItemProgress } from "./components/WorkItemProgress";
import { WorkItemAcceptModal } from "./components/WorkItemAcceptModal";
import { HumanTestPanel } from "./HumanTestPanel";
import type { AppNavigation, TaskTab, VerificationJumpTarget } from "./lib/navigation";
import { buildOperationJump } from "./lib/navigation";
import { explainCode, statusInfo } from "./lib/status";
import { mergeItemName } from "./lib/useTaskMergeQueue";
import type { Json, Task, WorkItem } from "./types";
import type { Hub } from "./useHub";
import { VerificationPanel } from "./VerificationPanel";

export type { TaskTab };

export function TaskPanel({
  hub,
  task,
  tabIntent,
  verificationIntent,
  nav,
}: {
  hub: Hub;
  task?: Task;
  tabIntent?: { tab: TaskTab; nonce: number } | null;
  verificationIntent?: VerificationJumpTarget | null;
  nav: AppNavigation;
}) {
  const [tab, setTab] = useState<TaskTab>(tabIntent?.tab ?? "overview");
  const [agentTarget, setAgentTarget] = useState<AgentTarget | null>(null);
  const progress = useAgentProgress(hub, task, tab === "agent" || (tab === "overview" && task?.state !== "draft"));
  const agent = progress.canQuery ? progress.summary.current?.value : undefined;
  const openAgent = (itemId: string | null, workspace = false) => {
    setAgentTarget(itemId ? { itemId, workspace } : null);
    setTab("agent");
  };
  const [cancelReason, setCancelReason] = useState("");
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [confirmComplete, setConfirmComplete] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [acceptingItem, setAcceptingItem] = useState<WorkItem | null>(null);

  useEffect(() => {
    if (tabIntent) { setAgentTarget(null); setTab(tabIntent.tab); }
  }, [tabIntent?.nonce]);

  if (!task) {
    return (
      <div className="ch-detail-pane">
        <EmptyState icon={<IconTasks size={20} />} title="选择任务查看详情" description="在左侧任务列表选择一条任务，或点击「提交任务」创建新任务。" />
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
  const requiredItems = task.work_items.filter(item => item.required && !item.assignment?.transferred_to);
  const acceptedWorkItems = requiredItems.filter(w => w.state === "accepted").length;
  const cancellation = task.cancellation as Json | null;

  const startDisabledReason = hub.whyCannot("task.command")
    ?? (closed ? "当前任务已关闭普通推进或已请求取消" : task.state !== "draft" ? `当前任务状态为「${statusInfo(task.state).label}」，仅草稿态可启动` : undefined);

  const canCompleteState = task.state === "active" || task.state === "waiting_input";
  const completeDisabledReason = hub.whyCannot("task.command")
    ?? (closed ? "当前任务已关闭普通推进或已请求取消"
      : !canCompleteState ? `当前任务状态为「${statusInfo(task.state).label}」，仅进行中或等待输入可申请完成`
        : task.input_status !== "valid" ? `当前输入状态为「${statusInfo(task.input_status).label}」，需先复核有效` : undefined);

  const reconcileAction = task.cancellation ? "task.cancel" : "task.command";
  const reconcileDisabledReason = hub.whyCannot(reconcileAction);

  const cancelDisabledReason = hub.whyCannot("task.cancel")
    ?? (task.cancellation ? "已存在取消请求，请通过「核对控制状态」查看停止进度" : !cancelReason.trim() ? "请先填写取消原因" : undefined);

  const submittedWorkItems = requiredItems.filter(w => w.state === "submitted").length;
  const allWorkItemsAccepted = requiredItems.length > 0 && acceptedWorkItems === requiredItems.length;
  const stepStates: ("done" | "active" | "pending" | "warn")[] = (() => {
    if (task.state === "draft") return ["active", "pending", "pending", "pending"];
    if (task.state === "completed") return ["done", "done", "done", "done"];
    if (paused || task.state === "cancelled" || task.state === "failed" || task.cancellation) return ["done", "warn", "pending", "pending"];
    if (task.blockers.length === 0 && allWorkItemsAccepted) return ["done", "done", "done", "active"];
    if (submittedWorkItems > 0 || allWorkItemsAccepted) return ["done", "done", "active", "pending"];
    return ["done", "active", "pending", "pending"];
  })();

  const guide = (() => {
    if (task.state === "draft") {
      return {
        tone: "info" as const,
        title: "下一步：启动任务",
        desc: "任务目前处于草稿状态，启动后服务端会初始化工作项，随后即可在「Agent 推进」中执行研发。",
      };
    }
    if (task.state === "completed") {
      return {
        tone: "success" as const,
        title: "任务已完成",
        desc: "普通推进已关闭并生成完成报告。如需上线发布，请前往左侧「交付对象」与「部署批准」推进。",
      };
    }
    if (task.cancellation || task.state === "cancelled" || task.state === "failed") {
      return {
        tone: "warn" as const,
        title: task.cancellation ? "已提交取消请求，等待停止核对" : `任务已结束（${statusInfo(task.state).label}）`,
        desc: "可通过右上角「核对控制状态」确认远端进程与资源释放进度。",
      };
    }
    if (paused) {
      return {
        tone: "warn" as const,
        title: "任务已暂停",
        desc: "暂停期间不再派发新工作，收到的回复会先保存。已启动的操作仍需在「操作状态查询与核对」中确认结果。恢复后，系统会重新检查哪些工作可以继续。",
      };
    }
    if (task.blockers.length === 0 && canCompleteState) {
      return {
        tone: "success" as const,
        title: "下一步：提交完成任务",
        desc: "当前快照未发现阻塞项，可点击「完成任务」由服务端校验并生成最终完成报告。",
      };
    }
    if (submittedWorkItems > 0) {
      return {
        tone: "info" as const,
        title: `下一步：检查并接受已提交工作项（${submittedWorkItems} 项）`,
        desc: "可在下方工作项列表中点击「接受工作项」，或前往「验证报告 / 人工测试」复核结果。",
      };
    }
    return {
      tone: "info" as const,
      title: "下一步：前往「Agent 推进」执行工作项",
      desc: task.blockers.length > 0
        ? `当前还有 ${task.blockers.length} 项完成条件待满足，请先在「Agent 推进」或「验证报告 / 人工测试」中逐项推进。`
        : "可在「Agent 推进」中启动会话与运行，完成后在「验证报告」和「人工测试」确认交付质量。",
    };
  })();

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>{task.declaration.title}</span>
              <StatusBadge value={task.state} />
            </h2>
            <div className="ch-detail-subtitle">
              <IdChip value={task.task_id} label="Task" />
              <span className="ch-tabular" title="任务业务数据版本号">业务 v{task.version}</span>
              <span>·</span>
              <span className="ch-tabular" title="提交暂停、恢复、取消或完成请求时，系统会核对任务的控制修订号">控制 r{task.control_revision}</span>
              <span>·</span>
              <span title="任务输入有效性状态与修订号">输入 <StatusBadge value={task.input_status} /> r{task.input_validity_revision}</span>
            </div>
          </div>

          <div className="ch-btn-group">
            {task.state === "draft" && (
              <ActionButton
                variant="primary"
                disabled={!hub.can("task.command") || closed}
                disabledReason={startDisabledReason}
                onClick={() => { void hub.command(`${taskPath(task.task_id)}/start`, version); }}
              >
                <IconPlay size={12} />
                <span>启动任务</span>
              </ActionButton>
            )}
            {!closed && (task.state === "active" || paused) && (
              <ActionButton
                variant={paused ? "primary" : "default"}
                disabled={!hub.can("task.command")}
                disabledReason={hub.whyCannot("task.command")}
                title={paused ? "重新检查哪些工作可以继续" : "暂停后不再派发新工作，仍需核对正在运行的操作"}
                onClick={() => { void hub.command(`${taskPath(task.task_id)}/${paused ? "resume" : "pause"}`, version); }}
              >
                {paused && <IconPlay size={12} />}
                <span>{paused ? "恢复任务" : "暂停任务"}</span>
              </ActionButton>
            )}
            {canCompleteState && !closed && (
              <ActionButton
                variant={task.blockers.length ? "default" : "primary"}
                disabled={!hub.can("task.command") || !!completeDisabledReason}
                disabledReason={completeDisabledReason}
                onClick={() => setConfirmComplete(true)}
              >
                <IconCheckCircle size={13} />
                <span>完成任务</span>
              </ActionButton>
            )}
            <ActionButton
              disabled={!hub.can(reconcileAction)}
              disabledReason={reconcileDisabledReason}
              onClick={() => {
                void hub.command(`${taskPath(task.task_id)}/reconcile`, {
                  expected_version: task.version,
                  expected_control_revision: task.control_revision,
                  purpose: task.cancellation ? "cancellation" : "completion",
                });
              }}
            >
              核对控制状态
            </ActionButton>
            <ActionButton
              disabled={!hub.identity}
              onClick={() => { void hub.refresh(); }}
              title="刷新项目快照与任务最新状态"
            >
              <IconRefresh size={13} />
              <span>刷新状态</span>
            </ActionButton>
            <ActionButton
              variant="danger"
              disabled={!hub.can("task.cancel") || deleting}
              disabledReason={hub.whyCannot("task.cancel")}
              onClick={() => setConfirmDelete(true)}
              title="删除当前任务（若仍有运行中的任务、开发环境、预览或已被 Release 引用则会被拦截）"
            >
              <IconTrash size={13} />
              <span>删除任务</span>
            </ActionButton>
          </div>
        </div>

        <div className="ch-tabs" role="tablist" aria-label="任务详情视图">
          <button type="button" role="tab" className="ch-tab" aria-selected={tab === "overview"} onClick={() => setTab("overview")}>
            <span>概览与控制</span>
            {task.blockers.length > 0 && <span className="ch-nav-badge warn">{task.blockers.length}</span>}
          </button>
          <button type="button" role="tab" className="ch-tab" aria-selected={tab === "agent"} onClick={() => openAgent(null)}>
            <span>Agent 推进</span>
          </button>
          <button type="button" role="tab" className="ch-tab" aria-selected={tab === "verification"} onClick={() => setTab("verification")}>
            <span>验证报告</span>
          </button>
          <button type="button" role="tab" className="ch-tab" aria-selected={tab === "human_test"} onClick={() => setTab("human_test")}>
            <span>人工测试</span>
          </button>
        </div>
      </div>

      <div className="ch-detail-scroll" role="tabpanel">
        {tab === "overview" && (
          <>
            <section className={`ch-guide-bar ${guide.tone}`} aria-label="任务流程指引">
              <div className="ch-workflow-steps">
                {([
                  ["1", "创建草稿", () => setTab("overview")],
                  ["2", "启动与推进", () => setTab("agent")],
                  ["3", "验证与人测", () => setTab("verification")],
                  ["4", "接受并完成", () => setTab("overview")],
                ] as const).map(([num, label, onStepClick], idx) => (
                  <span key={num} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <button
                      type="button"
                      className={`ch-step-pill ${stepStates[idx]}`}
                      onClick={onStepClick}
                      title={`点击切换到「${label}」相关视图`}
                    >
                      <span className="ch-step-pill-num">{num}</span>
                      <span>{label}</span>
                    </button>
                    {idx < 3 && <span className="ch-step-sep" aria-hidden="true">→</span>}
                  </span>
                ))}
              </div>
              <div className="ch-guide-row">
                <div className="ch-guide-text">
                  <div className="ch-guide-title">{guide.title}</div>
                  <div className="ch-guide-desc">{guide.desc}</div>
                </div>
                <div className="ch-btn-group">
                  {task.state !== "draft" && !closed && (
                    <>
                      <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => openAgent(null)}>
                        前往 Agent 推进
                      </button>
                      <button type="button" className="ch-btn ch-btn-sm" onClick={() => setTab("verification")}>
                        验证报告
                      </button>
                      <button type="button" className="ch-btn ch-btn-sm" onClick={() => setTab("human_test")}>
                        人工测试
                      </button>
                    </>
                  )}
                </div>
              </div>
            </section>

            {agent ? (
              <WorkItemProgress task={task} agent={agent} selectedId={null} onSelect={openAgent}
                onWorkspace={id => openAgent(agent.work_items.find(item => item.workspace_id === id)?.work_item_id ?? null, true)} />
            ) : <div className="ch-goal-box">{task.declaration.goal}</div>}
            {progress.summary.current?.error && <Callout tone="warn">暂时无法读取工作项费用和会话进度。请在「Agent 推进」里刷新状态。</Callout>}

            <div className="ch-stat-strip">
              <div className="ch-stat-tile">
                <span className="ch-stat-label">预算上限</span>
                <span className="ch-stat-value ch-mono">
                  {task.declaration.budget.amount} {task.declaration.budget.currency}
                </span>
              </div>
              <div className="ch-stat-tile">
                <span className="ch-stat-label">必需工作项进度</span>
                <span className="ch-stat-value">
                  {requiredItems.length > 0 ? `${acceptedWorkItems} / ${requiredItems.length} 已接受` : "尚未拆解"}
                </span>
              </div>
              <div className="ch-stat-tile">
                <span className="ch-stat-label">完成条件</span>
                <span className="ch-stat-value" style={{ color: task.blockers.length > 0 ? "var(--warn-fg)" : "var(--success-fg)" }}>
                  {task.blockers.length > 0 ? `${task.blockers.length} 项待满足` : "无阻塞"}
                </span>
              </div>
              <div className="ch-stat-tile">
                <span className="ch-stat-label">任务推进</span>
                <span className="ch-stat-value">
                  {closed ? "已关闭" : paused ? "已暂停" : "开放"}
                </span>
              </div>
            </div>

            {task.state !== "draft" && <MergeTaskProgress hub={hub} task={task} nav={nav} onAccept={setAcceptingItem} />}

            {task.completion_report_id && (
              <CompletionReportView
                hub={hub}
                taskId={task.task_id}
                reportId={task.completion_report_id}
                nav={nav}
              />
            )}

            {cancellation && (
              <Callout tone="warn" title="已请求取消 · 停止与资源释放进度以服务端核对结果为准">
                <div style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 8 }}>
                  <KeyValueGrid
                    items={[
                      { label: "取消原因", value: String(cancellation.cancel_reason ?? "—") },
                      { label: "请求时间", value: <TimeText value={cancellation.cancel_requested_at as string | undefined} /> },
                      { label: "控制修订", value: cancellation.control_revision != null ? `r${String(cancellation.control_revision)}` : "—" },
                      { label: "请求 ID", value: <IdChip value={cancellation.command_id as string | undefined} /> },
                    ]}
                  />
                  <JsonDrawer value={cancellation} title="查看取消记录详情" />
                </div>
              </Callout>
            )}

            {task.blockers.length > 0 && (
              <details className="ch-disclosure">
                <summary>
                  <span className="ch-btn-group">
                    <IconAlert size={15} style={{ color: "var(--warn-fg)" }} />
                    <span>待满足的完成条件（{task.blockers.length}）</span>
                  </span>
                  <IconChevronDown size={14} />
                </summary>
                <div className="ch-disclosure-body ch-blocker-list">
                  {task.blockers.map((blocker, idx) => {
                    const explained = explainCode(blocker.code);
                    const targetId = blocker.object_id ?? task.task_id;
                    const isOp = blocker.object_kind === "operation" && !!blocker.object_id;
                    const isMerge = isOp && blocker.object_id!.startsWith("merge-entry-");
                    return (
                      <div className="ch-blocker-card" key={`${blocker.code}-${targetId}-${idx}`}>
                        <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0 }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <strong style={{ color: "var(--warn-fg)" }}>{explained.title}</strong>
                            {explained.title !== blocker.code && <span className="ch-code-tag">{blocker.code}</span>}
                          </div>
                          {explained.hint && <span className="ch-muted">{explained.hint}</span>}
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
                          <span className="ch-muted" style={{ fontSize: 11 }}>{blocker.object_kind}</span>
                          <IdChip
                            value={targetId}
                            onClick={isMerge
                              ? () => nav.openMergeQueue(blocker.object_id!, task.task_id)
                              : isOp
                                ? () => nav.openOperation(buildOperationJump(blocker.object_id!, { taskId: task.task_id }))
                                : undefined}
                            jumpTitle={isMerge ? "前往合并队列查看该条目" : "前往操作状态查询核对该阻塞操作"}
                          />
                        </div>
                      </div>
                    );
                  })}
                </div>
              </details>
            )}

            {hub.snapshot?.available_actions.includes("resource.read") && (
              <TaskResources hub={hub} taskId={task.task_id} />
            )}

            <details className="ch-disclosure" open={!agent}>
              <summary>工作项编号与交付确认 ({task.work_items.length})<IconChevronDown size={14} /></summary>
              <div className="ch-disclosure-body ch-form-stack">
              <div className="ch-section-head">
                <h3 className="ch-section-title">逐项确认</h3>
                <div className="ch-btn-group">
                  <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openMergeQueue(undefined, task.task_id)}>
                    <IconGitMerge size={12} />
                    <span>合并队列</span>
                  </button>
                  {task.work_items.length > 0 && (
                    <button type="button" className="ch-btn ch-btn-sm" onClick={() => openAgent(null)}>
                      进入 Agent 推进
                    </button>
                  )}
                </div>
              </div>
              {task.work_items.length === 0 ? (
                <p className="ch-muted">当前任务尚无工作项；草稿任务启动后由服务端初始化工作项。</p>
              ) : (
                <div className="ch-card" style={{ padding: 0, gap: 0 }}>
                  {task.work_items.map(item => (
                    <div className="ch-work-item-row" key={item.work_item_id}>
                      <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 0, flex: 1 }}>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <StatusBadge value={item.state} />
                          {item.assignment && <strong>{mergeItemName(item.assignment.key)}</strong>}
                          <span className="ch-code-tag">{item.assignment?.transferred_to ? "已移交" : item.required ? "必需" : "可选"}</span>
                          {item.revision != null && <span className="ch-muted ch-tabular" style={{ fontSize: 11 }}>r{item.revision}</span>}
                          <span style={{ fontWeight: 500 }}>{item.goal}</span>
                        </div>
                        {(item.blocked_reason || item.accepted_input_set_ref) && (
                          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 12 }}>
                            {item.blocked_reason && (
                              <span className="ch-muted" style={{ color: "var(--warn-fg)" }}>
                                阻塞：{explainCode(item.blocked_reason).title} ({item.blocked_reason})
                              </span>
                            )}
                            {item.accepted_input_set_ref && (
                              <IdChip value={item.accepted_input_set_ref.object_id} label="已接受 InputSet" />
                            )}
                          </div>
                        )}
                      </div>
                      <div className="ch-btn-group" style={{ flexShrink: 0 }}>
                        {item.state === "submitted" && requiredItems.includes(item) && !closed && !paused && (
                          <ActionButton
                            size="sm"
                            variant="primary"
                            disabled={!hub.can("task.command")}
                            disabledReason={hub.whyCannot("task.command")}
                            onClick={() => setAcceptingItem(item)}
                          >
                            接受工作项
                          </ActionButton>
                        )}
                        <IdChip value={item.work_item_id} />
                      </div>
                    </div>
                  ))}
                </div>
              )}
              </div>
            </details>

            {!task.ordinary_progress_closed && (
              <section className="ch-section">
                <details className="ch-danger-zone">
                  <summary>
                    <span>危险操作 · 请求取消任务</span>
                    <IconChevronDown size={14} />
                  </summary>
                  <div className="ch-danger-zone-body">
                    <p className="ch-muted">
                      提交取消请求会更新控制修订并停止后续推进；进程停止与资源释放以服务端核对结果为准，取消不会自动回滚已有改动。
                    </p>
                    <form
                      style={{ display: "flex", gap: 8, alignItems: "center" }}
                      onSubmit={e => {
                        e.preventDefault();
                        if (!cancelDisabledReason) setConfirmCancel(true);
                      }}
                    >
                      <input
                        className="ch-input"
                        aria-label="取消原因"
                        value={cancelReason}
                        maxLength={160}
                        onChange={e => setCancelReason(e.target.value)}
                        placeholder="请填写明确取消原因…"
                        required
                      />
                      <ActionButton
                        type="submit"
                        variant="danger"
                        disabled={!hub.can("task.cancel") || !cancelReason.trim() || !!task.cancellation}
                        disabledReason={cancelDisabledReason}
                      >
                        请求取消
                      </ActionButton>
                    </form>
                  </div>
                </details>
              </section>
            )}

            <section className="ch-section">
              <JsonDrawer value={task} title="查看 Task 原始数据 JSON" />
            </section>
          </>
        )}

        {tab === "agent" && <AgentPanel hub={hub} task={task} nav={nav} progress={progress} initialTarget={agentTarget} />}
        {tab === "verification" && <VerificationPanel hub={hub} task={task} jumpTarget={verificationIntent} nav={nav} />}
        {tab === "human_test" && <HumanTestPanel hub={hub} task={task} nav={nav} />}
      </div>

      <ConfirmDialog
        open={confirmComplete}
        title="确认提交 Task 完成并生成完成报告？"
        confirmLabel="确认提交完成"
        danger={false}
        busy={hub.busy}
        description={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>
              即将对任务 <strong>{task.declaration.title}</strong> 提交完成命令（业务 v{task.version} / 控制 r{task.control_revision} / 输入 r{task.input_validity_revision}）。
            </p>
            {task.blockers.length > 0 && (
              <Callout tone="warn" title={`当前快照仍有 ${task.blockers.length} 项阻塞`}>
                服务端会在同一事务内重新检查全部完成条件（必需工作项已接受、正式报告有效、人测要求已满足、所有相关写操作已结束）；若有未满足项将拒绝完成，不会生成完成报告。
              </Callout>
            )}
            <p className="ch-muted">
              完成后将关闭普通推进并生成不可变的完成报告；如需发布，请另行创建 Release 并部署。
            </p>
          </div>
        }
        onCancel={() => setConfirmComplete(false)}
        onConfirm={() => {
          setConfirmComplete(false);
          void hub.command(`${taskPath(task.task_id)}/complete`, version);
        }}
      />

      <ConfirmDialog
        open={confirmCancel}
        title="确认请求取消此任务？"
        confirmLabel="确认提交取消请求"
        busy={hub.busy}
        description={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>
              即将对任务 <strong>{task.declaration.title}</strong> 提交取消请求（业务 v{task.version} / 控制 r{task.control_revision}）。
            </p>
            <p className="ch-muted">取消原因：{cancelReason.trim()}</p>
            <p className="ch-muted">取消请求生效后将停止后续推进，但不会自动回滚代码，也不会强制释放尚未确认停止的资源。</p>
          </div>
        }
        onCancel={() => setConfirmCancel(false)}
        onConfirm={() => {
          setConfirmCancel(false);
          void hub.command(`${taskPath(task.task_id)}/cancel`, {
            expected_version: task.version,
            expected_control_revision: task.control_revision,
            cancel_reason: cancelReason.trim(),
          });
        }}
      />

      <ConfirmDialog
        open={confirmDelete}
        title="确认删除此任务？"
        confirmLabel="确认删除任务"
        busy={deleting || hub.busy}
        description={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>
              即将删除任务 <strong>{task.declaration.title}</strong>（<span className="ch-code-inline">{task.task_id}</span>）。
            </p>
            <p className="ch-muted" style={{ margin: 0 }}>
              删除后任务及其关联的 Agent Session 会从列表中移除；如果任务下还有运行中的 Run、未销毁的开发环境/预览、未结束的人测/合并队列，或已经被 Release 引用，服务端会直接拦截并提示原因。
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
