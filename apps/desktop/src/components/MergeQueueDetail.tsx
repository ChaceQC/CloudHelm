import { useEffect, useState } from "react";
import { taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { statusInfo } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import { mergeItemName } from "../lib/useTaskMergeQueue";
import type { AcceptanceMode, MergeQueueView, PendingCommand, Task } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { FinalVerification } from "./FinalVerification";
import { IconArrowUpRight, IconChevronDown, IconCode, IconFileCheck, IconGitMerge, IconRefresh } from "./Icons";
import { MergeReviewSection } from "./MergeReviewSection";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const ACCEPTANCE_MODE_LABELS: Record<AcceptanceMode, string> = {
  none: "构建核验（无自动验收）",
  commands: "命令验收",
  http_checks: "HTTP 检查验收",
};

export function MergeQueueDetail({
  hub,
  entryId,
  queueRank,
  nav,
  onMutated,
}: {
  hub: Hub;
  entryId: string;
  queueRank: number | null;
  nav: AppNavigation;
  onMutated: () => void;
}) {
  const [reportId, setReportId] = useState("");
  const [buildOpId, setBuildOpId] = useState("");
  const [conclusion, setConclusion] = useState<"" | "approved" | "changes_requested">("");
  const [reason, setReason] = useState("");
  const [confirmAction, setConfirmAction] = useState<"merge" | "withdraw" | null>(null);

  const inlineAction = useCommandAction(hub);
  const dialogAction = useCommandAction(hub);
  const reviewAction = useCommandAction(hub);

  const {
    data: view,
    loading,
    refreshing,
    error,
    refreshError,
    reload: reloadDetail,
  } = useScopedQuery<MergeQueueView>({
    hub,
    route: entryId ? `/api/merge-queue/${encodeURIComponent(entryId)}` : undefined,
    enabled: Boolean(entryId),
    resetKey: `${hub.generation ?? ""}\0${entryId}`,
    deps: [hub.domainRevs.mergeQueue],
  });

  const entryTaskId = view?.entry.task_id ?? "";
  const taskQuery = useScopedQuery<Task>({
    hub,
    route: entryTaskId ? taskPath(entryTaskId) : undefined,
    enabled: Boolean(entryTaskId && hub.availableActions.includes("resource.read")),
    resetKey: `${hub.generation ?? ""}\0mq-task\0${entryTaskId}`,
    deps: [hub.domainRevs.tasks],
  });
  const task = taskQuery.data;

  const refresh = () => {
    onMutated();
    reloadDetail();
  };

  // 仅在切换到另一个 entryId 时重置表单与弹窗状态，后台刷新绝不清空已填审查理由。
  useEffect(() => {
    setReportId("");
    setBuildOpId("");
    setConclusion("");
    setReason("");
    setConfirmAction(null);
    inlineAction.clearError();
    dialogAction.clearError();
    reviewAction.clearError();
  }, [entryId]);

  useEffect(() => {
    if (!view) return;
    const reports = view.eligible_report_ids ?? [];
    const reviewedReport = view.review?.verification_report_id;
    setReportId(previous => (
      previous && reports.includes(previous)
        ? previous
        : reviewedReport && reports.includes(reviewedReport)
          ? reviewedReport
          : reports[0] ?? ""
    ));
    const builds = view.eligible_build_operation_ids ?? [];
    const reviewedBuild = view.review?.build_operation_id;
    setBuildOpId(previous => (
      previous && builds.includes(previous)
        ? previous
        : reviewedBuild && builds.includes(reviewedBuild)
          ? reviewedBuild
          : builds[0] ?? ""
    ));
  }, [view]);

  if (!entryId) {
    return (
      <div className="ch-detail-pane">
        <EmptyState
          icon={<IconGitMerge size={20} />}
          title="选择合并队列条目"
          description="从左侧选择待审查、排队中或历史合入条目，即可就地审阅代码差异并提交审查意见。"
        />
      </div>
    );
  }

  if (error && !view) {
    return (
      <div className="ch-detail-pane">
        <div className="ch-detail-scroll">
          <ErrorNotice
            code={error}
            prefix="读取合并队列条目失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={refresh}>重新读取</button>}
          />
        </div>
      </div>
    );
  }

  if (!view) {
    return (
      <div className="ch-detail-pane">
        <EmptyState icon={<IconGitMerge size={20} />} title={loading ? "正在读取队列条目…" : "等待加载"} />
      </div>
    );
  }

  const { entry, attempt, review, composition } = view;
  const acceptanceMode: AcceptanceMode = view.acceptance_mode ?? entry.acceptance_mode ?? "none";
  const eligibleReports = view.eligible_report_ids ?? [];
  const eligibleBuilds = view.eligible_build_operation_ids ?? [];
  const useBuildEvidence = acceptanceMode === "none" && (eligibleBuilds.length > 0 || eligibleReports.length === 0);
  const selectedEvidence = useBuildEvidence ? buildOpId : reportId;
  const isTerminal = entry.state === "merged" || entry.state === "withdrawn";
  const isMultiDev = Boolean(composition && composition.sources.length > 1);

  const mergeLockKey = `merge:${entry.entry_id}:merge`;
  const withdrawLockKey = `merge:${entry.entry_id}:withdraw`;
  const retryLockKey = `merge:${entry.entry_id}:retry`;
  const reconcileLockKey = `merge:${entry.entry_id}:reconcile`;
  const reviewLockKey = `merge:${entry.entry_id}:review`;

  const mergeRunning = dialogAction.isRunning(mergeLockKey);
  const withdrawRunning = dialogAction.isRunning(withdrawLockKey);
  const retryRunning = inlineAction.isRunning(retryLockKey);
  const reconcileRunning = inlineAction.isRunning(reconcileLockKey);
  const reviewSubmitting = reviewAction.isRunning(reviewLockKey);

  const taskTitle = task?.declaration.title || `任务 ${shortenId(entry.task_id, 10, 4)}`;
  const taskGoal = task?.declaration.goal?.trim() || "";
  const workItemId = entry.candidate.binding.work_item_id;

  const taskRevs = task
    ? {
      expected_version: task.version,
      expected_control_revision: task.control_revision,
      expected_input_validity_revision: task.input_validity_revision,
    }
    : {
      expected_version: entry.version,
      expected_control_revision: entry.control_revision,
      expected_input_validity_revision: entry.input_validity_revision,
    };

  const effectiveRank = isTerminal ? null : (view.queue_rank ?? queueRank);
  const isHead = !isTerminal && (view.is_head ?? (effectiveRank === 1));
  const targetBranch = entry.source?.target_branch;
  const sourcePrefix = entry.source?.source_prefix;
  const stale = task && (task.control_revision !== entry.control_revision
    || task.input_validity_revision !== entry.input_validity_revision || task.input_status !== "valid");
  const blocked = !task ? "请先刷新任务状态"
    : stale ? "条目绑定的输入已过期，请核对任务和工作区"
      : task.state !== "active" || task.ordinary_progress_closed || task.cancellation ? "当前任务不能继续推进" : undefined;
  const reviewMatchesCurrent = review?.conclusion === "approved"
    && review.attempt_id === entry.attempt_id
    && review.integrated_commit === attempt?.snapshot?.candidate_commit
    && (useBuildEvidence
      ? review.build_operation_id === buildOpId
      : review.verification_report_id === reportId);

  const mergeDisabledReason = hub.whyCannot("candidate.submit", mergeLockKey)
    ?? blocked
    ?? (!isHead ? "仅当前目标分支队首允许合入"
      : entry.state !== "awaiting_evidence" ? `当前状态为「${statusInfo(entry.state, "review").label}」，需等待集成与构建验收`
        : !selectedEvidence ? (useBuildEvidence ? "还没有适用于本次集成的成功构建记录" : "还没有适用于本次集成的通过报告")
          : !reviewMatchesCurrent
            ? (useBuildEvidence ? "请先审查并批准本次集成提交和所选构建记录" : "请先审查并批准本次集成提交和所选报告")
            : undefined);

  const retryDisabledReason = hub.whyCannot("candidate.submit", retryLockKey)
    ?? blocked
    ?? (!["conflict", "awaiting_evidence", "queued"].includes(entry.state)
      ? `当前状态「${statusInfo(entry.state, "review").label}」不可发起重新集成` : undefined);

  const withdrawDisabledReason = hub.whyCannot("candidate.submit", withdrawLockKey)
    ?? (["applying", "merged", "withdrawn"].includes(entry.state)
      ? `当前状态「${statusInfo(entry.state, "review").label}」不可撤回` : undefined);

  const reconcileDisabledReason = hub.whyCannot("candidate.submit", reconcileLockKey)
    ?? (!["preparing", "applying"].includes(entry.state)
      ? "仅准备中或合入中的条目需要核对原尝试" : undefined);

  const reviewDisabledReason = hub.whyCannot("review.submit", reviewLockKey)
    ?? blocked
    ?? (entry.state !== "awaiting_evidence" ? "仅等待验收状态的条目可提交审查"
      : !selectedEvidence ? (useBuildEvidence ? "请先完成本次集成的构建" : "请先完成本次集成的正式验收")
        : !conclusion ? "请选择审查结论"
          : !reason.trim() ? "请填写明确的审查理由" : undefined);

  const findPending = (conflict: PendingCommand | null): PendingCommand | null => (
    conflict ? hub.pending.find(p => p.idempotency_key === conflict.idempotency_key) ?? null : null
  );

  const inlinePending = findPending(inlineAction.pendingConflict);
  const dialogPending = findPending(dialogAction.pendingConflict);
  const reviewPending = findPending(reviewAction.pendingConflict);

  const retryingInlinePending = Boolean(inlinePending && hub.isBusy(`retry:${inlinePending.idempotency_key}`));
  const retryingDialogPending = Boolean(dialogPending && hub.isBusy(`retry:${dialogPending.idempotency_key}`));
  const retryingReviewPending = Boolean(reviewPending && hub.isBusy(`retry:${reviewPending.idempotency_key}`));

  const openDiffDrawer = (focusPath?: string) => {
    nav.openDrawer({
      kind: "diff",
      taskId: entry.task_id,
      workItemId,
      title: focusPath ? `${taskTitle} · ${focusPath}` : `${taskTitle} · 代码差异`,
      ...(focusPath ? { focusPath } : {}),
    });
  };

  const retryPending = async (
    target: PendingCommand,
    actionHook: ReturnType<typeof useCommandAction>,
    onOk?: () => void,
  ) => {
    const outcome = await hub.retry(target);
    if (outcome.ok) {
      actionHook.clearError();
      refresh();
      onOk?.();
    } else if (outcome.error) {
      actionHook.setError(outcome.error);
    }
  };

  const runInlineAdvance = async (action: "retry" | "reconcile") => {
    const lockKey = action === "retry" ? retryLockKey : reconcileLockKey;
    const outcome = await inlineAction.run(
      `/api/merge-queue/${encodeURIComponent(entry.entry_id)}/advance`,
      {
        ...taskRevs,
        attempt_id: entry.attempt_id,
        action,
      },
      "POST",
      { lockKey, actionKey: lockKey },
    );
    if (outcome.ok) refresh();
  };

  const runDialogAdvance = async (action: "merge" | "withdraw"): Promise<boolean> => {
    const body: Record<string, unknown> = {
      ...taskRevs,
      attempt_id: entry.attempt_id,
      action,
    };
    if (action === "merge") {
      if (mergeDisabledReason) return false;
      if (useBuildEvidence) body.build_operation_id = buildOpId;
      else body.verification_report_id = reportId;
    }
    const lockKey = action === "merge" ? mergeLockKey : withdrawLockKey;
    const outcome = await dialogAction.run(
      `/api/merge-queue/${encodeURIComponent(entry.entry_id)}/advance`,
      body,
      "POST",
      { lockKey, actionKey: lockKey },
    );
    if (outcome.ok) {
      refresh();
      return true;
    }
    return false;
  };

  const handleReviewSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (reviewDisabledReason || reviewSubmitting) return;
    const outcome = await reviewAction.run(
      `/api/merge-queue/${encodeURIComponent(entry.entry_id)}/review`,
      {
        ...taskRevs,
        attempt_id: entry.attempt_id,
        ...(useBuildEvidence ? { build_operation_id: buildOpId } : { verification_report_id: reportId }),
        conclusion,
        reason: reason.trim(),
      },
      "POST",
      { lockKey: reviewLockKey },
    );
    if (outcome.ok) {
      setReason("");
      setConclusion("");
      refresh();
    }
  };

  const handleSelectReport = (nextId: string) => {
    if (nextId !== reportId) {
      setReportId(nextId);
      setConclusion("");
    }
  };

  const handleSelectBuild = (nextId: string) => {
    if (nextId !== buildOpId) {
      setBuildOpId(nextId);
      setConclusion("");
    }
  };

  const changedCount = attempt?.changed_paths.length ?? 0;

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header no-tabs">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>{taskTitle}</span>
              <StatusBadge value={entry.state} domain="review" />
              {effectiveRank !== null && (
                <span className="ch-code-tag">{isHead ? "#1 分支队首" : `队列 #${effectiveRank}`}</span>
              )}
              {targetBranch && <span className="ch-code-tag ch-mono">目标 {targetBranch}</span>}
            </h2>
            <div className="ch-detail-subtitle">
              <IdChip
                value={entry.task_id}
                label="所属任务"
                onClick={() => nav.openTask(entry.task_id, "overview")}
                jumpTitle="打开所属任务详情"
              />
              <span>入队于 <TimeText value={entry.created_at} /></span>
              <span>{ACCEPTANCE_MODE_LABELS[acceptanceMode]}</span>
            </div>
          </div>

          <div className="ch-btn-group">
            {!isTerminal && (
              <ActionButton
                variant="primary"
                size="sm"
                disabled={!hub.can("candidate.submit", mergeLockKey) || !!mergeDisabledReason || mergeRunning}
                disabledReason={mergeDisabledReason}
                onClick={() => {
                  dialogAction.clearError();
                  setConfirmAction("merge");
                }}
              >
                <IconGitMerge size={13} />
                <span>{mergeRunning ? "合入中…" : "执行合入"}</span>
              </ActionButton>
            )}
            {["preparing", "applying"].includes(entry.state) && (
              <ActionButton
                size="sm"
                disabled={!hub.can("candidate.submit", reconcileLockKey) || !!reconcileDisabledReason || reconcileRunning}
                disabledReason={reconcileDisabledReason}
                onClick={() => { void runInlineAdvance("reconcile"); }}
              >
                {reconcileRunning ? "核对中…" : "核对原尝试"}
              </ActionButton>
            )}
            {["conflict", "awaiting_evidence", "queued"].includes(entry.state) && (
              <ActionButton
                size="sm"
                disabled={!hub.can("candidate.submit", retryLockKey) || !!retryDisabledReason || retryRunning}
                disabledReason={retryDisabledReason}
                onClick={() => { void runInlineAdvance("retry"); }}
              >
                {retryRunning ? "集成中…" : "重新集成"}
              </ActionButton>
            )}
            {!["applying", "merged", "withdrawn"].includes(entry.state) && (
              <ActionButton
                size="sm"
                variant="danger"
                disabled={!hub.can("candidate.submit", withdrawLockKey) || !!withdrawDisabledReason || withdrawRunning}
                disabledReason={withdrawDisabledReason}
                onClick={() => {
                  dialogAction.clearError();
                  setConfirmAction("withdraw");
                }}
              >
                {withdrawRunning ? "撤回中…" : "撤回条目"}
              </ActionButton>
            )}
            <button type="button" className="ch-btn ch-btn-sm" disabled={loading || refreshing} onClick={refresh}>
              <IconRefresh size={12} />
              <span>{refreshing ? "刷新中…" : "刷新"}</span>
            </button>
          </div>
        </div>
      </div>

      <div className="ch-detail-scroll">
        {refreshError && (
          <ErrorNotice
            tone="warn"
            code={refreshError}
            prefix="刷新合并队列条目失败"
            action={(
              <button type="button" className="ch-btn ch-btn-sm" onClick={reloadDetail}>
                重试
              </button>
            )}
          />
        )}
        {inlineAction.error && (
          <ErrorNotice
            code={inlineAction.error}
            prefix="队列操作失败"
            action={inlinePending ? (
              <ActionButton
                type="button"
                size="sm"
                disabled={retryingInlinePending}
                onClick={() => { void retryPending(inlinePending, inlineAction); }}
              >
                {retryingInlinePending ? "核对中…" : "核对结果"}
              </ActionButton>
            ) : undefined}
          />
        )}
        {task && stale && !isTerminal && (
          <Callout tone="warn" title="任务输入已变化">
            入队时为控制 r{entry.control_revision}、输入 r{entry.input_validity_revision}。请先核对原操作或撤回条目，再基于当前输入重新提交候选。
          </Callout>
        )}
        {entry.state === "merged" && (entry.verification_report_id || entry.build_operation_id) && (
          <Callout
            tone="success"
            title="本次集成已合入目标分支"
            action={entry.verification_report_id ? (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => nav.openVerification(entry.task_id, entry.verification_report_id!)}
              >
                查看正式报告
              </button>
            ) : entry.build_operation_id ? (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => nav.openOperation({
                  kind: "build",
                  ownerId: entry.task_id,
                  operationId: entry.build_operation_id!,
                  autoQuery: true,
                })}
              >
                查看构建记录
              </button>
            ) : undefined}
          >
            {entry.verification_report_id
              ? (task?.state === "active" ? "可在所属任务中确认并接受对应工作项。" : "可查看当时批准的正式报告与下方审查记录。")
              : (task?.state === "active" ? "本次集成以构建产物完成合入，可在所属任务中接受对应工作项。" : "可查看当时批准的构建记录与下方审查记录。")}
          </Callout>
        )}

        {/* 首屏：需求摘要 + 改动概览 + 就地查看代码差异 */}
        <section className="ch-mq-hero" aria-label="代码改动摘要">
          <div className="ch-mq-hero-top">
            <div style={{ display: "flex", flexDirection: "column", gap: 6, flex: 1, minWidth: 220 }}>
              <strong style={{ fontSize: 14 }}>改动摘要</strong>
              {taskGoal ? (
                <p className="ch-mq-goal" title={taskGoal}>{taskGoal}</p>
              ) : (
                <p className="ch-mq-goal ch-muted">未加载到任务详细目标，点击右侧按钮可直接审阅完整代码差异。</p>
              )}
              <div className="ch-mq-summary-meta">
                <span>
                  目标分支：<strong className="ch-mono" style={{ color: "var(--text-primary)" }}>{targetBranch || "默认分支"}</strong>
                  {sourcePrefix ? <span className="ch-mono">（前缀 {sourcePrefix}）</span> : null}
                </span>
                {attempt?.state === "prepared" && (
                  <span>改动文件：<strong style={{ color: "var(--text-primary)" }}>{changedCount} 个</strong></span>
                )}
                {attempt?.state === "conflict" && (
                  <span style={{ color: "var(--danger-fg)", fontWeight: 500 }}>
                    冲突文件：{attempt.conflict_paths.length} 个
                  </span>
                )}
                {isMultiDev && composition && (
                  <span>多开发组合：来自 {composition.sources.length} 个开发项</span>
                )}
              </div>
            </div>

            <div className="ch-btn-group">
              <ActionButton
                type="button"
                variant="primary"
                size="sm"
                onClick={() => openDiffDrawer()}
              >
                <IconCode size={13} />
                <span>查看代码差异</span>
              </ActionButton>
              {entry.verification_report_id && (
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  onClick={() => nav.openVerification(entry.task_id, entry.verification_report_id!)}
                >
                  <IconFileCheck size={13} />
                  <span>验收报告</span>
                </button>
              )}
              {!entry.verification_report_id && entry.build_operation_id && (
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  onClick={() => nav.openOperation({
                    kind: "build",
                    ownerId: entry.task_id,
                    operationId: entry.build_operation_id!,
                    autoQuery: true,
                  })}
                >
                  <IconFileCheck size={13} />
                  <span>构建记录</span>
                </button>
              )}
            </div>
          </div>

          {!attempt ? (
            <p className="ch-muted" style={{ margin: 0 }}>
              {entry.state === "queued"
                ? "正在排队等待前一条处理完成后自动生成集成尝试。"
                : "正在准备集成尝试，请稍后刷新查看改动文件清单。"}
            </p>
          ) : attempt.state === "conflict" ? (
            <Callout tone="danger" title="三方合并发生冲突">
              <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 4 }}>
                <span>
                  目标分支最新提交与当前候选存在冲突，请返工解决冲突后重新提交，或撤回此条目。
                </span>
                {attempt.conflict_paths.length > 0 && (
                  <div className="ch-mq-file-list">
                    {attempt.conflict_paths.map(path => (
                      <button
                        key={path}
                        type="button"
                        className="ch-mq-file-row"
                        onClick={() => openDiffDrawer(path)}
                        title={`在右侧抽屉查看 ${path} 的代码差异`}
                      >
                        <span className="ch-mq-file-path">
                          <IconCode size={12} />
                          <span>{path}</span>
                        </span>
                        <span className="ch-mq-file-right">
                          <span className="ch-mq-file-action">
                            <span>查看差异</span>
                            <IconArrowUpRight size={11} />
                          </span>
                        </span>
                      </button>
                    ))}
                  </div>
                )}
                {attempt.conflict_paths_truncated && (
                  <span className="ch-muted" style={{ fontSize: 12 }}>冲突文件较多，列表已截断。</span>
                )}
              </div>
            </Callout>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              <div className="ch-section-head">
                <span className="ch-field-label">改动文件（{changedCount}）· 点击任意文件定位查看 Diff</span>
              </div>
              {changedCount === 0 ? (
                <p className="ch-muted" style={{ margin: 0 }}>相对目标分支暂无文件改动。</p>
              ) : (
                <div className="ch-mq-file-list" role="list" aria-label="相对目标分支改动的文件列表">
                  {attempt.changed_paths.map(path => {
                    const ownerKey = isMultiDev ? composition?.file_owners[path] : undefined;
                    return (
                      <button
                        key={path}
                        type="button"
                        role="listitem"
                        className="ch-mq-file-row"
                        onClick={() => openDiffDrawer(path)}
                        title={`打开 ${path} 的代码差异`}
                      >
                        <span className="ch-mq-file-path">
                          <IconCode size={12} />
                          <span>{path}</span>
                        </span>
                        <span className="ch-mq-file-right">
                          {ownerKey && <span className="ch-code-tag">{mergeItemName(ownerKey)}</span>}
                          <span className="ch-mq-file-action">
                            <span>查看 Diff</span>
                            <IconArrowUpRight size={11} />
                          </span>
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </section>

        {task && isHead && !blocked && entry.state === "awaiting_evidence" && attempt?.state === "prepared" && attempt.snapshot && (
          <FinalVerification key={entry.attempt_id} hub={hub} view={view} task={task} nav={nav} onMutated={refresh} />
        )}

        <MergeReviewSection
          hub={hub}
          taskId={entry.task_id}
          entryState={entry.state}
          review={review}
          acceptanceMode={acceptanceMode}
          useBuildEvidence={useBuildEvidence}
          reportIds={eligibleReports}
          reportId={reportId}
          setReportId={handleSelectReport}
          buildOperationIds={eligibleBuilds}
          buildOperationId={buildOpId}
          setBuildOperationId={handleSelectBuild}
          conclusion={conclusion}
          setConclusion={setConclusion}
          reason={reason}
          setReason={setReason}
          reviewError={reviewAction.error}
          reviewDisabledReason={reviewDisabledReason}
          reviewLockKey={reviewLockKey}
          submitting={reviewSubmitting}
          reviewPending={reviewPending}
          retryingPending={retryingReviewPending}
          onRetryPending={reviewPending ? () => {
            void retryPending(reviewPending, reviewAction, () => {
              setReason("");
              setConclusion("");
            });
          } : undefined}
          onSubmit={handleReviewSubmit}
          nav={nav}
        />

        {/* 底部折叠区：11 个内部哈希/修订/命令 ID 等技术追踪信息 */}
        <section className="ch-section">
          <details className="ch-disclosure">
            <summary>
              <span>技术追踪（哈希、修订、命令与组合来源）</span>
              <IconChevronDown size={14} />
            </summary>
            <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <KeyValueGrid
                items={[
                  { label: "队列条目 ID", value: <IdChip value={entry.entry_id} /> },
                  {
                    label: "所属任务 ID",
                    value: (
                      <IdChip
                        value={entry.task_id}
                        onClick={() => nav.openTask(entry.task_id, "overview")}
                        jumpTitle="打开所属任务"
                      />
                    ),
                  },
                  { label: "任务版本与修订", value: `v${taskRevs.expected_version} · 控制 r${taskRevs.expected_control_revision} · 输入 r${taskRevs.expected_input_validity_revision}` },
                  { label: "当前尝试 ID", value: <IdChip value={entry.attempt_id} /> },
                  { label: composition ? "组合候选 ID" : "原始候选 ID", value: <IdChip value={entry.candidate.candidate_id} /> },
                  { label: composition ? "组合提交 SHA" : "原始候选提交", value: <IdChip value={entry.candidate.candidate_commit} /> },
                  { label: composition ? "集成工作项 ID" : "所属工作项 ID", value: <IdChip value={workItemId} /> },
                  { label: "来源输入集", value: <IdChip value={entry.source_input_set_ref.object_id} /> },
                  { label: "目标分支基线提交", value: <IdChip value={attempt?.base_commit} /> },
                  { label: "最终集成候选 ID", value: <IdChip value={attempt?.snapshot?.candidate_id} /> },
                  { label: "最终集成提交 SHA", value: <IdChip value={attempt?.snapshot?.candidate_commit} /> },
                  {
                    label: "已绑定验收报告",
                    value: entry.verification_report_id ? (
                      <IdChip
                        value={entry.verification_report_id}
                        onClick={() => nav.openVerification(entry.task_id, entry.verification_report_id!)}
                        jumpTitle="查看该正式验收报告"
                      />
                    ) : (acceptanceMode === "none" ? "无自动验收" : "尚未绑定"),
                  },
                  ...(entry.build_operation_id ? [{
                    label: "已绑定构建操作",
                    value: (
                      <IdChip
                        value={entry.build_operation_id}
                        onClick={() => nav.openOperation({
                          kind: "build",
                          ownerId: entry.task_id,
                          operationId: entry.build_operation_id!,
                          autoQuery: true,
                        })}
                        jumpTitle="查看该构建操作"
                      />
                    ),
                  }] : []),
                  { label: "合入命令 ID", value: <IdChip value={entry.apply_command_id} /> },
                  { label: "入队时间", value: <TimeText value={entry.created_at} /> },
                ]}
              />

              {composition && (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  <div className="ch-section-head">
                    <strong style={{ fontSize: 12 }}>多开发组合来源</strong>
                    <IdChip label="组合操作" value={composition.operation_id} />
                  </div>
                  <div className="ch-btn-group">
                    <IdChip label="起始提交" value={composition.base_commit} />
                    <IdChip label="集成工作区" value={composition.workspace_id} />
                    <span className="ch-muted">输入 r{composition.input_validity_revision} · 共同约定 v{composition.contract_revision}</span>
                  </div>
                  {composition.sources.map(source => (
                    <div key={source.work_item_id} className="ch-card-subtle">
                      <div className="ch-btn-group">
                        <strong>{mergeItemName(source.key)}</strong>
                        <IdChip value={source.work_item_id} />
                        <span className="ch-muted">分工 v{source.plan_revision} · 共同约定 v{source.contract_revision}</span>
                      </div>
                      <div className="ch-btn-group">
                        <IdChip label="原始候选" value={source.candidate_id} />
                        <IdChip label="原始提交" value={source.candidate_commit} />
                        <IdChip label="原工作区" value={source.workspace_id} />
                        {source.owner_session_id && <IdChip label="负责会话" value={source.owner_session_id} />}
                      </div>
                    </div>
                  ))}
                </div>
              )}

              <JsonDrawer value={view} title="查看原始数据 JSON" />
            </div>
          </details>
        </section>
      </div>

      <ConfirmDialog
        open={confirmAction === "merge"}
        title="确认合入目标分支？"
        confirmLabel="确认提交合入"
        danger={false}
        busy={mergeRunning}
        description={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>
              即将把「<strong>{taskTitle}</strong>」的集成提交合入目标分支
              {targetBranch ? <> <strong>{targetBranch}</strong></> : "（项目默认分支）"}。
            </p>
            <p className="ch-muted">最终提交：{attempt?.snapshot?.candidate_commit}</p>
            <p className="ch-muted">
              {useBuildEvidence ? `已批准的构建操作：${buildOpId}` : `已批准的正式报告：${reportId}`}
            </p>
            {dialogAction.error && (
              <ErrorNotice
                code={dialogAction.error}
                prefix="提交合入失败"
                action={dialogPending ? (
                  <ActionButton
                    type="button"
                    size="sm"
                    disabled={retryingDialogPending}
                    onClick={() => {
                      void retryPending(dialogPending, dialogAction, () => setConfirmAction(null));
                    }}
                  >
                    {retryingDialogPending ? "核对中…" : "核对结果"}
                  </ActionButton>
                ) : undefined}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (mergeRunning) return;
          dialogAction.clearError();
          setConfirmAction(null);
        }}
        onConfirm={() => {
          void (async () => {
            const ok = await runDialogAdvance("merge");
            if (ok) setConfirmAction(null);
          })();
        }}
      />

      <ConfirmDialog
        open={confirmAction === "withdraw"}
        title="确认撤回此合并队列条目？"
        confirmLabel="确认撤回"
        busy={withdrawRunning}
        description={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>
              确定撤回「<strong>{taskTitle}</strong>」的合并队列条目（<span className="ch-code-inline">{shortenId(entry.entry_id, 14, 6)}</span>）？
            </p>
            {dialogAction.error && (
              <ErrorNotice
                code={dialogAction.error}
                prefix="撤回条目失败"
                action={dialogPending ? (
                  <ActionButton
                    type="button"
                    size="sm"
                    disabled={retryingDialogPending}
                    onClick={() => {
                      void retryPending(dialogPending, dialogAction, () => setConfirmAction(null));
                    }}
                  >
                    {retryingDialogPending ? "核对中…" : "核对结果"}
                  </ActionButton>
                ) : undefined}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (withdrawRunning) return;
          dialogAction.clearError();
          setConfirmAction(null);
        }}
        onConfirm={() => {
          void (async () => {
            const ok = await runDialogAdvance("withdraw");
            if (ok) setConfirmAction(null);
          })();
        }}
      />
    </article>
  );
}
