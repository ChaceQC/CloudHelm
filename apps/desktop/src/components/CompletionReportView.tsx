import { useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import type { AppNavigation } from "../lib/navigation";
import type { TaskCompletionReport } from "../types";
import type { Hub } from "../useHub";
import { IconCheckCircle, IconFileCheck } from "./Icons";
import { Callout, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export function CompletionReportView({
  hub,
  taskId,
  reportId,
  nav,
}: {
  hub: Hub;
  taskId: string;
  reportId: string;
  nav: AppNavigation;
}) {
  const [report, setReport] = useState<TaskCompletionReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [expanded, setExpanded] = useState(false);

  const load = () => {
    setExpanded(true);
    setLoading(true);
    setError("");
    void hub.query<TaskCompletionReport>(`${taskPath(taskId)}/completion-report`).then(data => {
      setReport(data);
    }).catch(reason => {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    }).finally(() => setLoading(false));
  };

  return (
    <Callout
      tone="success"
      title="已生成唯一 Task 完成报告"
      action={
        <button type="button" className="ch-btn ch-btn-sm" onClick={expanded && report ? () => setExpanded(false) : load} disabled={loading}>
          <IconFileCheck size={12} />
          <span>{loading ? "读取中…" : expanded && report ? "收起报告" : "查看完成报告"}</span>
        </button>
      }
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 10, marginTop: 4 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <span>完成报告标识：</span>
          <IdChip value={reportId} />
        </div>

        {error && <ErrorNotice code={error} prefix="读取完成报告失败" />}

        {expanded && report && (
          <div className="ch-card" style={{ marginTop: 4 }}>
            <div className="ch-section-head">
              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                <IconCheckCircle size={15} style={{ color: "var(--success-fg)" }} />
                <strong style={{ fontSize: 13 }}>不可变完成依据与提交事实</strong>
              </div>
              <TimeText value={report.committed_at_utc} />
            </div>

            <KeyValueGrid
              items={[
                { label: "完成报告 ID", value: <IdChip value={report.report_id} /> },
                { label: "提交业务版本", value: `v${report.committed_version}` },
                { label: "提交控制修订", value: `r${report.committed_control_revision}` },
                { label: "输入有效性修订", value: `r${report.basis.input_validity_revision}` },
                { label: "最终候选", value: <IdChip value={report.basis.final_candidate_ref.object_id} /> },
                { label: "已合入源码提交", value: <IdChip value={report.basis.integrated_source_ref.revision} /> },
                { label: "需求引用", value: <IdChip value={report.basis.requirement_ref.object_id} /> },
                { label: "验收资产引用", value: <IdChip value={report.basis.acceptance_assets_ref.object_id} /> },
                { label: "输入集引用", value: <IdChip value={report.basis.input_set_ref.object_id} /> },
              ]}
            />

            <div className="ch-section">
              <div className="ch-section-head">
                <span className="ch-field-label">人工测试门槛事实</span>
                <StatusBadge value={report.basis.human_test.conclusion ?? (report.basis.human_test.is_completion_gate ? "unknown" : "skipped")} label={report.basis.human_test.conclusion ? undefined : report.basis.human_test.is_completion_gate ? "待确认" : "策略未设为门槛"} />
              </div>
              <KeyValueGrid
                items={[
                  { label: "策略设为完成门槛", value: report.basis.human_test.is_completion_gate ? "是" : "否" },
                  { label: "允许按策略跳过", value: report.basis.human_test.skip_allowed ? "是" : "否" },
                  { label: "人测会话", value: <IdChip value={report.basis.human_test.session_id} /> },
                  { label: "结论主体", value: report.basis.human_test.concluded_by ? <IdChip value={report.basis.human_test.concluded_by.subject_id} /> : "—" },
                  { label: "结论时间", value: <TimeText value={report.basis.human_test.concluded_at_utc} /> },
                  { label: "跳过原因", value: report.basis.human_test.skip_reason ?? "—" },
                ]}
              />
            </div>

            <div className="ch-section">
              <div className="ch-section-head">
                <span className="ch-field-label">
                  已覆盖必需检查 ({report.basis.required_check_ids.length}) 与绑定证据 ({report.basis.required_evidence_refs.length})
                </span>
              </div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                {report.basis.required_evidence_refs.map((ref, idx) => (
                  <IdChip
                    key={`${ref.object_id}-${idx}`}
                    value={ref.object_id}
                    label={ref.authority ?? ref.kind}
                    onClick={ref.object_id.startsWith("verification-") ? () => nav.openVerification(taskId, ref.object_id) : undefined}
                    jumpTitle="在验证报告标签查看此报告"
                  />
                ))}
              </div>
            </div>

            <JsonDrawer value={report} title="查看完整完成报告 JSON" />
          </div>
        )}
      </div>
    </Callout>
  );
}
