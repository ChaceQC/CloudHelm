import { useEffect, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import { isSelectedMergeEntry, mergeItemName, useTaskMergeQueue } from "../lib/useTaskMergeQueue";
import type { BuildView, MergeQueueView, Task, VerificationView, WorkItem } from "../types";
import type { Hub } from "../useHub";
import { IconClose } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge } from "./Primitives";

export function WorkItemAcceptModal({
  hub,
  task,
  workItem,
  initialReport,
  close,
}: {
  hub: Hub;
  task: Task;
  workItem: WorkItem;
  initialReport?: VerificationView | null;
  close: () => void;
}) {
  const { view, acceptances, error: queueError } = useTaskMergeQueue(hub, task);
  const [loadedView, setLoadedView] = useState<VerificationView | null>(null);
  const [loadedBuild, setLoadedBuild] = useState<BuildView | null>(null);
  const [loadedMerge, setLoadedMerge] = useState<MergeQueueView | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const options = acceptances.filter(({ item }) => item.work_item_id === workItem.work_item_id);
  const match = initialReport
    ? options.find(({ entry }) => entry.verification_report_id === initialReport.report.report_id)
    : options.find(({ entry }) => isSelectedMergeEntry(entry, view)) ?? options[0];
  const entry = match?.entry;
  const reportId = entry?.verification_report_id ?? null;
  const buildOpId = !reportId ? (entry?.build_operation_id ?? null) : null;
  const report = reportId && loadedView?.report.report_id === reportId ? loadedView?.report : undefined;
  const buildView = buildOpId && loadedBuild?.record.operation_id === buildOpId ? loadedBuild : undefined;
  const mergeDetail = entry && loadedMerge?.entry.entry_id === entry.entry_id ? loadedMerge : undefined;
  const selectedReport = !!reportId && reportId === view?.selected_report_id;
  const isBuildOnly = Boolean(!reportId && buildOpId);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  useEffect(() => {
    setLoadedView(null);
    setLoadedBuild(null);
    setLoadedMerge(null);
    if (!entry) return;
    let current = true;
    setError("");
    if (reportId) {
      void hub.query<VerificationView>(`${taskPath(task.task_id)}/verifications/${encodeURIComponent(reportId)}`, () => current)
        .then(setLoadedView)
        .catch(reason => { if (!sessionChanged(reason)) setError(codeOf(reason)); });
    } else if (buildOpId) {
      void Promise.all([
        hub.query<BuildView>(`${taskPath(task.task_id)}/builds/${encodeURIComponent(buildOpId)}`, () => current),
        hub.query<MergeQueueView>(`/api/merge-queue/${encodeURIComponent(entry.entry_id)}`, () => current),
      ]).then(([b, m]) => {
        if (!current) return;
        setLoadedBuild(b);
        setLoadedMerge(m);
      }).catch(reason => {
        if (!sessionChanged(reason)) setError(codeOf(reason));
      });
    }
    return () => { current = false; };
  }, [task.task_id, entry?.entry_id, reportId, buildOpId]);

  const buildInputSetRef = mergeDetail?.review?.input_set_ref
    ?? buildView?.record.fixed_inputs.source_input_set_ref
    ?? entry?.source_input_set_ref;
  const buildReady = Boolean(buildView && buildView.state === "succeeded" && buildInputSetRef);

  const revisions = {
    expected_version: task.version,
    expected_control_revision: task.control_revision,
    expected_input_validity_revision: task.input_validity_revision,
  };
  const blocked = hub.whyCannot("task.command")
    ?? (task.state !== "active" || task.ordinary_progress_closed || task.cancellation ? "当前任务不能继续推进"
      : workItem.state !== "submitted" ? "只能接受已提交的工作项"
        : isBuildOnly
          ? (!buildReady ? "请等待已合入的构建记录核对完成" : undefined)
          : (!report || !loadedView?.usable ? "请先取得适用于本工作项的正式合入报告" : undefined));
  const disabledReason = blocked ?? (!isBuildOnly && !selectedReport ? "请先选用这份正式报告" : undefined);

  const selectReport = async () => {
    if (blocked || !reportId) return;
    setSubmitting(true);
    const outcome = await hub.command(`${taskPath(task.task_id)}/verification-selection`, { ...revisions, report_id: reportId });
    setSubmitting(false);
    if (outcome.error) setError(outcome.error);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!match || disabledReason) return;
    if (!isBuildOnly && !report) return;
    if (isBuildOnly && (!buildOpId || !buildInputSetRef)) return;
    setError("");
    setSubmitting(true);
    const body = isBuildOnly ? {
      ...revisions,
      work_item_id: workItem.work_item_id,
      expected_work_item_revision: workItem.revision,
      expected_candidate_id: match.source.candidate_id,
      build_operation_id: buildOpId,
      input_set_ref: buildInputSetRef,
    } : {
      ...revisions,
      work_item_id: workItem.work_item_id,
      expected_work_item_revision: workItem.revision,
      expected_candidate_id: match.source.candidate_id,
      report_id: report!.report_id,
      input_set_ref: report!.evidence.input_set_ref,
    };
    const outcome = await hub.command(`${taskPath(task.task_id)}/work-items/accept`, body);
    setSubmitting(false);
    if (outcome.ok) close();
    else if (outcome.error) setError(outcome.error);
  };

  const loadingEvidence = Boolean(
    !queueError && !error && (!view || (entry && (reportId ? !report : !buildView))),
  );

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-accept-wi-title"
      onClick={e => { if (e.target === e.currentTarget && !submitting) close(); }}
    >
      <form className="ch-modal" onSubmit={handleSubmit}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-accept-wi-title" className="ch-modal-title">接受工作项结果</h2>
            <span className="ch-field-hint">
              工作项 r{workItem.revision} · 任务 v{task.version} / 控制 r{task.control_revision} / 输入 r{task.input_validity_revision}
            </span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <div className="ch-card-subtle">
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <IdChip value={workItem.work_item_id} label={mergeItemName(workItem.assignment?.key)} />
              <StatusBadge value={workItem.state} />
              <span className="ch-code-tag">{workItem.required ? "必需工作项" : "可选工作项"}</span>
            </div>
            <p style={{ margin: 0, fontSize: 13 }}>{workItem.goal}</p>
          </div>

          {queueError && <ErrorNotice code={queueError} prefix="读取合入记录失败" />}
          {loadingEvidence && <p className="ch-muted">正在核对合入记录和验证证据…</p>}
          {view && !entry && (
            <Callout tone="warn">
              {initialReport
                ? "这份报告未覆盖本工作项当前提交的版本，请从任务概览核对合入历史。"
                : workItem.assignment ? "本工作项当前提交的版本尚无有效合入记录。请核对组合来源和合入进度。"
                  : "当前工作区还没有本工作项的有效合入记录。请先将候选加入合并队列，完成构建验收、审查和合入。"}
            </Callout>
          )}
          {match && report && loadedView && (
            <>
              <KeyValueGrid items={[
                { label: "本项候选", value: <IdChip value={match.source.candidate_id} /> },
                { label: "本项原始提交", value: <IdChip value={match.source.candidate_commit} /> },
                { label: "合入记录", value: <IdChip value={match.entry.entry_id} /> },
                { label: "最终提交", value: <IdChip value={report.source_ref.revision} /> },
                { label: "正式报告", value: <IdChip value={report.report_id} /> },
                { label: "检查结果", value: <><StatusBadge value={report.evidence.result} /> {report.passed_check_ids.length}/{report.expected_check_ids.length}</> },
                { label: "报告绑定的输入集", value: <IdChip value={report.evidence.input_set_ref.object_id} /> },
              ]} />
              {!loadedView.usable ? (
                <Callout tone="warn">合入时的报告已不适用，请核对当前输入并重新验收。{loadedView.reason_code}</Callout>
              ) : selectedReport ? (
                <Callout tone="success">已匹配当前任务的正式验收报告。</Callout>
              ) : (
                <Callout tone="info" title="请先选用这份报告"
                  action={<ActionButton type="button" size="sm" disabled={submitting || !!blocked} disabledReason={blocked}
                    onClick={() => { void selectReport(); }}>选用这份报告</ActionButton>}>
                  {view?.selected_report_id ? "这会更换任务当前选用的正式报告。" : "该报告已用于合入，尚未选为任务的正式报告。"}
                </Callout>
              )}
              <JsonDrawer value={report.evidence.input_set_ref} title="查看报告绑定的输入集引用" />
            </>
          )}

          {match && isBuildOnly && buildView && buildInputSetRef && (
            <>
              <KeyValueGrid items={[
                { label: "本项候选", value: <IdChip value={match.source.candidate_id} /> },
                { label: "本项原始提交", value: <IdChip value={match.source.candidate_commit} /> },
                { label: "合入记录", value: <IdChip value={match.entry.entry_id} /> },
                { label: "最终提交", value: <IdChip value={mergeDetail?.attempt?.snapshot?.candidate_commit ?? buildView.record.fixed_inputs.candidate.candidate_commit} /> },
                { label: "构建操作", value: <IdChip value={buildOpId} /> },
                { label: "构建状态", value: <StatusBadge value={buildView.state} /> },
                { label: "绑定输入集", value: <IdChip value={buildInputSetRef.object_id} /> },
              ]} />
              <Callout tone={buildReady ? "success" : "warn"}>
                {buildReady
                  ? "该项目未配置自动验收，本次接受将直接绑定已合入的成功构建记录。"
                  : "构建操作尚未成功，暂无法据此接受工作项。"}
              </Callout>
              <JsonDrawer value={buildInputSetRef} title="查看绑定的输入集引用" />
            </>
          )}

          {error && <ErrorNotice code={error} prefix="工作项接受未完成" />}
        </div>

        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !!disabledReason}
            disabledReason={disabledReason}
          >
            {submitting ? "正在提交接受…" : "确认接受工作项"}
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
