import { useEffect, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import { shortenId } from "../lib/format";
import { useTaskMergeQueue } from "../lib/useTaskMergeQueue";
import type { VerificationListView, VerificationSummaryItem } from "../types";
import type { Hub } from "../useHub";
import { CheckProgress, useProductCheck, type ReleaseDraft } from "./ProductCheck";
import { ActionButton, Callout, ErrorNotice, IdChip } from "./Primitives";

export function ReleasePreparation({ hub, setDraft }: {
  hub: Hub; setDraft: (value: ReleaseDraft | null) => void;
}) {
  const [taskId, setTaskId] = useState(() =>
    (hub.tasks.find(t => t.state === "completed") ?? hub.tasks[0])?.task_id ?? "");
  const [reportId, setReportId] = useState("");
  const [resourceTask, setResourceTask] = useState("");
  const [reports, setReports] = useState<VerificationSummaryItem[]>([]);
  const [error, setError] = useState("");
  const task = hub.tasks.find(t => t.task_id === taskId);
  const queue = useTaskMergeQueue(hub, task);
  const merged = queue.view?.entries.filter(e => e.task_id === taskId && e.state === "merged");
  const eligible = reports.filter(r => r.usable && merged?.some(e => e.verification_report_id === r.report_id));
  const selected = eligible.find(r => r.report_id === reportId)
    ?? eligible.find(r => r.report_id === queue.view?.selected_report_id) ?? eligible[0];
  const check = useProductCheck(hub, taskId, selected?.report_id ?? "");
  const draft = check.run?.state === "succeeded" ? check.run.release_request : null;
  useEffect(() => { setDraft(draft); }, [draft, setDraft]);
  useEffect(() => {
    setReports([]); setError("");
    if (!taskId) return;
    let current = true;
    void hub.query<VerificationListView>(`${taskPath(taskId)}/verifications`, () => current)
      .then(result => { if (current) setReports(result.items); })
      .catch(reason => { if (current && !sessionChanged(reason)) setError(codeOf(reason)); });
    return () => { current = false; };
  }, [taskId, task?.version, hub.generation]);

  const resources = hub.tasks.filter(t => ["draft", "active"].includes(t.state)
    && !t.ordinary_progress_closed && !t.cancellation && t.input_status === "valid");
  const reason = hub.whyCannot("project.manage") ?? hub.whyCannot("operation.request")
    ?? hub.whyCannot("fact.archive") ?? hub.whyCannot("operation.query")
    ?? (!resourceTask ? hub.whyCannot("task.command") : undefined)
    ?? (!selected ? "需要已合入且仍然适用的正式报告。" : check.active ? "请等待原验证结束。"
      : check.run?.state === "unknown" ? "请核对原操作。" : undefined);
  return <>
    <label className="ch-field">
      <span className="ch-field-label">来源任务</span>
      <select className="ch-select" value={taskId} onChange={e => { setTaskId(e.target.value); setReportId(""); }}>
        {hub.tasks.map(t => <option key={t.task_id} value={t.task_id}>{t.declaration.title} · {shortenId(t.task_id)}</option>)}
      </select>
    </label>
    {(error || queue.error) && <ErrorNotice code={error || queue.error} />}
    {selected ? <label className="ch-field">
      <span className="ch-field-label">已合入的正式报告</span>
      <select className="ch-select" value={selected.report_id} onChange={e => setReportId(e.target.value)}>
        {eligible.map(r => <option key={r.report_id} value={r.report_id}>
          通过 {r.passed_count} 项 · {r.report_id}
        </option>)}
      </select>
    </label> : <Callout tone="info">请选择已通过正式验收并完成合入的任务。</Callout>}
    {selected && !draft && !check.active && <label className="ch-field">
      <span className="ch-field-label">隔离运行所用的资源任务</span>
      <select className="ch-select" value={resourceTask} onChange={e => setResourceTask(e.target.value)}>
        <option value="">新建零预算的发布验证草稿</option>
        {resources.map(t => <option key={t.task_id} value={t.task_id}>{t.declaration.title} · {shortenId(t.task_id)}</option>)}
      </select>
      <span className="ch-field-hint">验证会占用一个开发重任务槽。新建的草稿保留在项目中，不调用模型，已完成的来源任务保持原状。</span>
    </label>}
    {!draft && <ActionButton type="button" variant="primary" disabled={!!reason} disabledReason={reason}
      onClick={() => void check.start("release-validations", {
        expected_version: task!.version, report_id: selected!.report_id, resource_task_id: resourceTask || null,
        expected_project_revision: hub.snapshot!.project.revision,
      })}>{check.active ? "正在验证三份镜像…" : "验证并准备发布"}</ActionButton>}
    <CheckProgress check={check} />
    {draft && <div className="ch-card-subtle">
      <strong>已核对运行证据，请确认发布内容</strong>
      <IdChip value={draft.build_operation_id} label="构建" />
      <IdChip value={draft.variant_digest} label="变体摘要" />
      {draft.verification_refs.map(ref => <IdChip key={ref.object_id} value={ref.object_id}
        label={ref.object_id === selected?.report_id ? "正式验收" : "运行验证"} />)}
      <IdChip value={draft.verification_configuration.config_revision_id} label="验证配置" />
      {Object.entries({ ...draft.verification_configuration.parameters, ...draft.verification_configuration.secret_refs })
        .map(([name, value]) => <span className="ch-mono" key={name}>{name} = {value}</span>)}
    </div>}
  </>;
}
