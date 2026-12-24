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
  const [buildOpId, setBuildOpId] = useState("");
  const [reports, setReports] = useState<VerificationSummaryItem[]>([]);
  const [error, setError] = useState("");
  const task = hub.tasks.find(t => t.task_id === taskId);
  const queue = useTaskMergeQueue(hub, task);
  const merged = queue.view?.entries.filter(e => e.task_id === taskId && e.state === "merged") ?? [];
  const eligibleReports = reports.filter(r => r.usable && merged.some(e => e.verification_report_id === r.report_id));
  const selectedReport = eligibleReports.find(r => r.report_id === reportId)
    ?? eligibleReports.find(r => r.report_id === queue.view?.selected_report_id) ?? eligibleReports[0];
  const eligibleBuilds = merged.filter(e => !e.verification_report_id && !!e.build_operation_id);
  const selectedBuild = !selectedReport
    ? (eligibleBuilds.find(e => e.build_operation_id === buildOpId)
      ?? eligibleBuilds.find(e => e.build_operation_id === queue.view?.selected_build_operation_id)
      ?? eligibleBuilds[0])
    : undefined;
  const subjectId = selectedReport?.report_id ?? selectedBuild?.build_operation_id ?? "";
  const check = useProductCheck(hub, taskId, subjectId);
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

  const reason = hub.whyCannot("project.manage") ?? hub.whyCannot("operation.request")
    ?? hub.whyCannot("fact.archive") ?? hub.whyCannot("operation.query")
    ?? hub.whyCannot("task.command")
    ?? (!selectedReport && !selectedBuild ? "需要已合入的正式验收报告或成功构建记录。" : check.active ? "请等待原验证结束。"
      : check.run?.state === "unknown" ? "请核对原操作。" : undefined);
  return <>
    <label className="ch-field">
      <span className="ch-field-label">来源任务</span>
      <select className="ch-select" value={taskId} onChange={e => { setTaskId(e.target.value); setReportId(""); setBuildOpId(""); }}>
        {hub.tasks.map(t => <option key={t.task_id} value={t.task_id}>{t.declaration.title} · {shortenId(t.task_id)}</option>)}
      </select>
    </label>
    {(error || queue.error) && <ErrorNotice code={error || queue.error} />}
    {selectedReport ? (
      <label className="ch-field">
        <span className="ch-field-label">已合入的正式报告</span>
        <select className="ch-select" value={selectedReport.report_id} onChange={e => setReportId(e.target.value)}>
          {eligibleReports.map(r => <option key={r.report_id} value={r.report_id}>
            通过 {r.passed_count} 项 · {r.report_id}
          </option>)}
        </select>
      </label>
    ) : selectedBuild ? (
      <label className="ch-field">
        <span className="ch-field-label">已合入的构建操作（无自动验收）</span>
        <select className="ch-select ch-input-mono" value={selectedBuild.build_operation_id ?? ""} onChange={e => setBuildOpId(e.target.value)}>
          {eligibleBuilds.map(entry => (
            <option key={entry.build_operation_id!} value={entry.build_operation_id!}>
              {entry.build_operation_id} · {shortenId(entry.candidate.candidate_commit, 10)}
            </option>
          ))}
        </select>
      </label>
    ) : <Callout tone="info">请选择已完成构建验收并合入的任务。</Callout>}
    {!draft && <ActionButton type="button" variant="primary" disabled={!!reason} disabledReason={reason}
      onClick={() => void check.start("release-validations", {
        expected_version: task!.version,
        ...(selectedReport
          ? { report_id: selectedReport.report_id }
          : { build_operation_id: selectedBuild!.build_operation_id }),
        resource_task_id: null,
        expected_project_revision: hub.snapshot!.project.revision,
      })}>{check.active ? "正在验证服务镜像…" : "验证并准备发布"}</ActionButton>}
    <CheckProgress check={check} />
    {draft && <div className="ch-card-subtle">
      <strong>已核对运行证据，请确认发布内容</strong>
      <IdChip value={draft.build_operation_id} label="构建" />
      <IdChip value={draft.variant_digest} label="变体摘要" />
      {draft.verification_refs.map(ref => <IdChip key={ref.object_id} value={ref.object_id}
        label={selectedReport && ref.object_id === selectedReport.report_id ? "正式验收" : "运行验证"} />)}
      <IdChip value={draft.verification_configuration.config_revision_id} label="验证配置" />
      {Object.entries({ ...draft.verification_configuration.parameters, ...draft.verification_configuration.secret_refs })
        .map(([name, value]) => <span className="ch-mono" key={name}>{name} = {value}</span>)}
      {Object.entries(draft.verification_configuration.config_files ?? {})
        .map(([slot, ref]) => (
          <span className="ch-mono" key={`config-file-${slot}`}>
            配置文件 {slot} = {ref.file_version_id} ({shortenId(ref.content_sha256, 12, 6)})
          </span>
        ))}
    </div>}
  </>;
}
