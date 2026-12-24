import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import type { AppNavigation } from "../lib/navigation";
import { statusInfo } from "../lib/status";
import { mergeItemName } from "../lib/useTaskMergeQueue";
import type { AcceptanceMode, MergeQueueView, Task } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { FinalVerification } from "./FinalVerification";
import { IconGitMerge, IconRefresh } from "./Icons";
import { MergeReviewSection } from "./MergeReviewSection";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const ACCEPTANCE_MODE_LABELS: Record<AcceptanceMode, string> = {
  none: "无自动验收（基于构建产物）",
  commands: "命令验收",
  http_checks: "HTTP 检查验收",
};

export function MergeQueueDetail({
  hub,
  entryId,
  queueRank,
  tasks,
  nav,
  onMutated,
}: {
  hub: Hub;
  entryId: string;
  queueRank: number | null;
  tasks: Task[];
  nav: AppNavigation;
  onMutated: () => void;
}) {
  const [view, setView] = useState<MergeQueueView | null>(null);
  const [loading, setLoading] = useState(false);
  const [revision, setRevision] = useState(0);
  const [error, setError] = useState("");
  const [reportId, setReportId] = useState("");
  const [buildOpId, setBuildOpId] = useState("");
  const [conclusion, setConclusion] = useState<"" | "approved" | "changes_requested">("");
  const [reason, setReason] = useState("");
  const [reviewError, setReviewError] = useState("");
  const [confirmAction, setConfirmAction] = useState<"merge" | "withdraw" | null>(null);

  const refresh = () => {
    onMutated();
    setRevision(n => n + 1);
  };

  useEffect(() => {
    if (!entryId) return;
    let current = true;
    setLoading(true);
    setError("");
    void hub.query<MergeQueueView>(`/api/merge-queue/${encodeURIComponent(entryId)}`, () => current).then(data => {
      setView(data);
      const reports = data.eligible_report_ids ?? [];
      const reviewedReport = data.review?.verification_report_id;
      setReportId(previous => reports.includes(previous) ? previous
        : reviewedReport && reports.includes(reviewedReport) ? reviewedReport : reports[0] ?? "");
      const builds = data.eligible_build_operation_ids ?? [];
      const reviewedBuild = data.review?.build_operation_id;
      setBuildOpId(previous => builds.includes(previous) ? previous
        : reviewedBuild && builds.includes(reviewedBuild) ? reviewedBuild : builds[0] ?? "");
    }).catch(reason => {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    }).finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [entryId, hub.snapshot?.cursor, revision]);

  useEffect(() => {
    setReviewError("");
    setReason("");
    setConclusion("");
    setConfirmAction(null);
  }, [view?.entry.attempt_id, view?.entry.state, view?.review?.review_id, reportId, buildOpId]);

  if (!entryId) {
    return (
      <div className="ch-detail-pane">
        <EmptyState
          icon={<IconGitMerge size={20} />}
          title="选择合并队列条目"
          description="从左侧选择排队中的候选，或从任务概览打开历史合入和撤回记录。"
        />
      </div>
    );
  }

  if (error) {
    return (
      <div className="ch-detail-pane">
        <div className="ch-detail-scroll">
          <ErrorNotice code={error} prefix="读取合并队列条目失败"
            action={<button className="ch-btn ch-btn-sm" onClick={refresh}>重新读取</button>} />
        </div>
      </div>
    );
  }

  if (!view) {
    return (
      <div className="ch-detail-pane">
        <EmptyState icon={<IconGitMerge size={20} />} title={loading ? "正在读取队列条目与尝试…" : "等待加载"} />
      </div>
    );
  }

  const { entry, attempt, review, composition } = view;
  const acceptanceMode: AcceptanceMode = view.acceptance_mode ?? entry.acceptance_mode ?? "none";
  const eligibleReports = view.eligible_report_ids ?? [];
  const eligibleBuilds = view.eligible_build_operation_ids ?? [];
  const useBuildEvidence = acceptanceMode === "none" && (eligibleBuilds.length > 0 || eligibleReports.length === 0);
  const selectedEvidence = useBuildEvidence ? buildOpId : reportId;

  const task = tasks.find(t => t.task_id === entry.task_id);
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

  const effectiveRank = view.queue_rank ?? queueRank;
  const isHead = view.is_head ?? (effectiveRank === 1);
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

  const mergeDisabledReason = hub.whyCannot("candidate.submit")
    ?? blocked
    ?? (!isHead ? "仅当前目标分支队首允许合入"
      : entry.state !== "awaiting_evidence" ? `当前状态为「${statusInfo(entry.state).label}」，需等待集成与构建验收`
        : !selectedEvidence ? (useBuildEvidence ? "还没有适用于本次集成的成功构建记录" : "还没有适用于本次集成的通过报告")
          : !reviewMatchesCurrent
            ? (useBuildEvidence ? "请先由人工审查并批准本次集成提交和所选构建记录" : "请先由人工审查并批准本次集成提交和所选报告")
            : undefined);

  const retryDisabledReason = hub.whyCannot("candidate.submit")
    ?? blocked
    ?? (!["conflict", "awaiting_evidence", "queued"].includes(entry.state)
      ? `当前状态「${statusInfo(entry.state).label}」不可发起重新集成` : undefined);

  const withdrawDisabledReason = hub.whyCannot("candidate.submit")
    ?? (["applying", "merged", "withdrawn"].includes(entry.state)
      ? `当前状态「${statusInfo(entry.state).label}」不可撤回` : undefined);

  const reconcileDisabledReason = hub.whyCannot("candidate.submit")
    ?? (!["preparing", "applying"].includes(entry.state)
      ? "仅准备中或合入中的条目需要核对原尝试" : undefined);

  const reviewDisabledReason = hub.whyCannot("review.submit")
    ?? blocked
    ?? (entry.state !== "awaiting_evidence" ? "仅等待验收状态的条目可提交人工审查"
      : !selectedEvidence ? (useBuildEvidence ? "请先完成本次集成的构建" : "请先完成本次集成的正式验收")
        : !conclusion ? "请选择人工审查结论"
          : !reason.trim() ? "请填写明确的审查理由" : undefined);

  const runAdvance = async (action: "merge" | "retry" | "withdraw" | "reconcile") => {
    const body: Record<string, unknown> = {
      ...taskRevs,
      attempt_id: entry.attempt_id,
      action,
    };
    if (action === "merge") {
      if (mergeDisabledReason) return;
      if (useBuildEvidence) body.build_operation_id = buildOpId;
      else body.verification_report_id = reportId;
    }
    const outcome = await hub.command(`/api/merge-queue/${encodeURIComponent(entry.entry_id)}/advance`, body);
    if (outcome.ok) refresh();
  };

  const handleReviewSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (reviewDisabledReason) return;
    setReviewError("");
    const outcome = await hub.command(`/api/merge-queue/${encodeURIComponent(entry.entry_id)}/review`, {
      ...taskRevs,
      attempt_id: entry.attempt_id,
      ...(useBuildEvidence ? { build_operation_id: buildOpId } : { verification_report_id: reportId }),
      conclusion,
      reason: reason.trim(),
    });
    if (outcome.ok) {
      setReason("");
      refresh();
    } else if (outcome.error) {
      setReviewError(outcome.error);
    }
  };

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header no-tabs">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>合并队列条目</span>
              {effectiveRank !== null && (
                <span className="ch-code-tag">{isHead ? "#1 分支队首" : `分支队列 #${effectiveRank}`}</span>
              )}
              {targetBranch && <span className="ch-code-tag ch-mono">分支 {targetBranch}</span>}
              {sourcePrefix && <span className="ch-code-tag ch-mono">前缀 {sourcePrefix}</span>}
              <StatusBadge value={entry.state} />
            </h2>
            <div className="ch-detail-subtitle">
              <IdChip value={entry.entry_id} label="Entry" />
              <IdChip
                value={entry.task_id}
                label="Task"
                onClick={() => nav.openTask(entry.task_id, "overview")}
                jumpTitle="跳转到所属任务详情"
              />
              <span className="ch-tabular">v{taskRevs.expected_version} · 控制 r{taskRevs.expected_control_revision} · 输入 r{taskRevs.expected_input_validity_revision}</span>
            </div>
          </div>

          <div className="ch-btn-group">
            <ActionButton
              variant="primary"
              size="sm"
              disabled={!hub.can("candidate.submit") || !!mergeDisabledReason}
              disabledReason={mergeDisabledReason}
              onClick={() => setConfirmAction("merge")}
            >
              <IconGitMerge size={13} />
              <span>执行合入</span>
            </ActionButton>
            {["preparing", "applying"].includes(entry.state) && (
              <ActionButton
                size="sm"
                disabled={!hub.can("candidate.submit") || !!reconcileDisabledReason}
                disabledReason={reconcileDisabledReason}
                onClick={() => { void runAdvance("reconcile"); }}
              >
                核对原尝试
              </ActionButton>
            )}
            {["conflict", "awaiting_evidence", "queued"].includes(entry.state) && (
              <ActionButton
                size="sm"
                disabled={!hub.can("candidate.submit") || !!retryDisabledReason}
                disabledReason={retryDisabledReason}
                onClick={() => { void runAdvance("retry"); }}
              >
                重新集成
              </ActionButton>
            )}
            {!["applying", "merged", "withdrawn"].includes(entry.state) && (
              <ActionButton
                size="sm"
                variant="danger"
                disabled={!hub.can("candidate.submit") || !!withdrawDisabledReason}
                disabledReason={withdrawDisabledReason}
                onClick={() => setConfirmAction("withdraw")}
              >
                撤回条目
              </ActionButton>
            )}
            <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={refresh}>
              <IconRefresh size={12} />
              <span>刷新</span>
            </button>
          </div>
        </div>
      </div>

      <div className="ch-detail-scroll">
        {task && stale && !["merged", "withdrawn"].includes(entry.state) && (
          <Callout tone="warn" title="任务输入已变化">
            入队时为控制 r{entry.control_revision}、输入 r{entry.input_validity_revision}。请先核对原操作或撤回条目，再基于当前输入重新保存候选。
          </Callout>
        )}
        {entry.state === "merged" && (entry.verification_report_id || entry.build_operation_id) && (
          <Callout
            tone="success"
            title="本次集成已合入"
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
              ? (task?.state === "active" ? "核对并选用本次合入的正式报告后，可在任务中接受对应工作项。" : "可以查看当时批准的正式报告和下方人工审查记录。")
              : (task?.state === "active" ? "本次集成以构建产物完成合入，可在任务中直接接受对应工作项。" : "可以查看当时批准的构建记录和下方人工审查记录。")}
          </Callout>
        )}

        <KeyValueGrid
          items={[
            { label: "目标分支", value: targetBranch ? <span className="ch-mono">{targetBranch}</span> : "默认分支" },
            ...(sourcePrefix ? [{ label: "源码前缀", value: <span className="ch-mono">{sourcePrefix}</span> }] : []),
            { label: "验收模式", value: ACCEPTANCE_MODE_LABELS[acceptanceMode] },
            { label: "当前尝试 ID", value: <IdChip value={entry.attempt_id} /> },
            { label: composition ? "组合候选 ID" : "原始候选 ID", value: <IdChip value={entry.candidate.candidate_id} /> },
            { label: composition ? "组合提交" : "原始候选提交", value: <IdChip value={entry.candidate.candidate_commit} /> },
            { label: composition ? "集成工作项" : "所属工作项", value: <IdChip value={entry.candidate.binding.work_item_id} /> },
            { label: "入队时间", value: <TimeText value={entry.created_at} /> },
            { label: "来源输入集", value: <IdChip value={entry.source_input_set_ref.object_id} /> },
            {
              label: "已绑定验证报告",
              value: entry.verification_report_id ? (
                <IdChip
                  value={entry.verification_report_id}
                  onClick={() => nav.openVerification(entry.task_id, entry.verification_report_id!)}
                  jumpTitle="前往所属任务查看该正式验收报告"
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
                  jumpTitle="查询该构建操作详情"
                />
              ),
            }] : []),
            { label: "合入命令 ID", value: <IdChip value={entry.apply_command_id} /> },
          ]}
        />

        {composition && (
          <section className="ch-section">
            <div className="ch-section-head">
              <h3 className="ch-section-title">本次入队的组合来源</h3>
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
          </section>
        )}

        {/* Integration Attempt */}
        <section className="ch-section">
          <div className="ch-section-head">
            <h3 className="ch-section-title">当前集成尝试</h3>
            {attempt && <StatusBadge value={attempt.state} />}
          </div>
          {!attempt ? (
            <p className="ch-muted">
              {entry.state === "queued"
                ? "正在排队，前一条完成后会自动开始合并。"
                : "合并结果尚未返回，请稍后刷新。"}
            </p>
          ) : attempt.state === "conflict" ? (
            <Callout tone="danger" title={`三方合并发生冲突${attempt.reason_code ? ` (${attempt.reason_code})` : ""}`}>
              <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 4 }}>
                <span className="ch-muted">目标分支当前提交 {<IdChip value={attempt.base_commit} />} 与候选 {<IdChip value={attempt.candidate_commit} />} 存在冲突。</span>
                {attempt.conflict_paths.length > 0 && (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {attempt.conflict_paths.map(p => <span className="ch-code-inline" key={p}>{p}</span>)}
                  </div>
                )}
                {attempt.conflict_paths_truncated && (
                  <span className="ch-muted" style={{ fontSize: 12 }}>冲突路径列表已达上限截断，请返工后重新生成候选版本入队或撤回此条目。</span>
                )}
              </div>
            </Callout>
          ) : (
            <div className="ch-card-subtle">
              <KeyValueGrid
                items={[
                  { label: "目标分支当前提交", value: <IdChip value={attempt.base_commit} /> },
                  { label: composition ? "组合提交 SHA" : "原始候选 SHA", value: <IdChip value={attempt.candidate_commit} /> },
                  { label: "最终集成候选 ID", value: <IdChip value={attempt.snapshot?.candidate_id} /> },
                  { label: "最终集成提交 SHA", value: <IdChip value={attempt.snapshot?.candidate_commit} /> },
                ]}
              />
              <details className="ch-disclosure">
                <summary>相对目标分支改动的文件 · {attempt.changed_paths.length}</summary>
                <div className="ch-disclosure-body ch-field">
                  {attempt.changed_paths.map(path => (
                    <div className="ch-btn-group" key={path}>
                      <code style={{ overflowWrap: "anywhere" }}>{path}</code>
                      {composition ? <span className="ch-muted">{mergeItemName(composition.file_owners[path])}</span>
                        : <IdChip label="工作项" value={entry.candidate.binding.work_item_id} />}
                    </div>
                  ))}
                </div>
              </details>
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
          setReportId={setReportId}
          buildOperationIds={eligibleBuilds}
          buildOperationId={buildOpId}
          setBuildOperationId={setBuildOpId}
          conclusion={conclusion}
          setConclusion={setConclusion}
          reason={reason}
          setReason={setReason}
          reviewError={reviewError}
          reviewDisabledReason={reviewDisabledReason}
          onSubmit={handleReviewSubmit}
          nav={nav}
        />

        <section className="ch-section">
          <JsonDrawer value={view} title="查看完整合并队列与尝试 JSON" />
        </section>
      </div>

      <ConfirmDialog
        open={confirmAction === "merge"}
        title="确认推进队首合入目标分支？"
        confirmLabel="确认提交合入"
        danger={false}
        busy={hub.busy}
        description={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>
              即将推进队列条目 <strong>{entry.entry_id}</strong> 合入目标分支
              {targetBranch ? <> <strong>{targetBranch}</strong></> : "（受管默认分支）"}。
            </p>
            <p className="ch-muted">绑定尝试：{entry.attempt_id}</p>
            <p className="ch-muted">最终提交：{attempt?.snapshot?.candidate_commit}</p>
            <p className="ch-muted">
              {useBuildEvidence ? `人工批准的构建操作：${buildOpId}` : `人工批准的正式报告：${reportId}`}
            </p>
          </div>
        }
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => { setConfirmAction(null); void runAdvance("merge"); }}
      />

      <ConfirmDialog
        open={confirmAction === "withdraw"}
        title="确认撤回此合并队列条目？"
        confirmLabel="确认撤回"
        busy={hub.busy}
        description={
          <p style={{ margin: 0 }}>
            确定撤回队列条目 <strong>{entry.entry_id}</strong>？
          </p>
        }
        onCancel={() => setConfirmAction(null)}
        onConfirm={() => { setConfirmAction(null); void runAdvance("withdraw"); }}
      />
    </article>
  );
}
