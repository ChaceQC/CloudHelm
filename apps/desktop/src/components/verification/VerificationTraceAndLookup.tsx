import { shortenId } from "../../lib/format";
import type { AppNavigation } from "../../lib/navigation";
import type { FixedCandidateView, VerificationView } from "../../types";
import { IconChevronDown, IconSearch } from "../Icons";
import { ActionButton, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, TimeText } from "../Primitives";
import { translateApplicability, translateReasonCode } from "./verificationHelpers";

export function VerificationTraceSection({
  view,
  taskId,
  nav,
  isExpert,
  candidate,
  loadingCand,
  candError,
  onLoadCandidate,
}: {
  view: VerificationView;
  taskId: string;
  nav: AppNavigation;
  isExpert: boolean;
  candidate: FixedCandidateView | null;
  loadingCand: boolean;
  candError: string;
  onLoadCandidate: (candidateId: string) => void;
}) {
  return (
    <details className="ch-disclosure" open={isExpert || undefined}>
      <summary>
        <span>报告溯源与候选版本核对</span>
        <IconChevronDown size={14} />
      </summary>
      <div className="ch-disclosure-body ch-stack">
        <KeyValueGrid
          items={[
            { label: "候选版本", value: <IdChip value={view.report.candidate_id} /> },
            {
              label: "构建操作",
              value: (
                <IdChip
                  value={view.report.build_operation_id}
                  onClick={() => nav.openOperation({
                    kind: "build",
                    ownerId: taskId,
                    operationId: view.report.build_operation_id,
                    autoQuery: true,
                  })}
                />
              ),
            },
            { label: "验证轮次", value: <IdChip value={view.report.round_id} /> },
            { label: "候选源码提交", value: <IdChip value={view.report.source_ref.revision} /> },
            { label: "验收时间", value: <TimeText value={view.report.evidence.observed_at} /> },
            { label: "控制 / 输入修订", value: `r${view.report.control_revision} / r${view.report.input_validity_revision}` },
            { label: "资产包摘要", value: <IdChip value={view.report.asset_bundle_digest} /> },
            { label: "输入集摘要", value: <IdChip value={view.report.input_set.set_digest} /> },
          ]}
        />

        <div className="ch-card-subtle">
          <div className="ch-section-head">
            <span className="ch-field-label">关联候选版本核对</span>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={loadingCand}
              onClick={() => onLoadCandidate(view.report.candidate_id)}
            >
              {loadingCand ? "查询中…" : candidate ? "刷新候选详情" : "查看候选版本"}
            </button>
          </div>
          {candError && <ErrorNotice code={candError} prefix="读取候选版本失败" />}
          {candidate && (
            <div className="ch-stack-sm">
              <KeyValueGrid
                items={[
                  { label: "候选版本 ID", value: <IdChip value={candidate.record.candidate_id} /> },
                  { label: "创建时间", value: <TimeText value={candidate.record.created_at} /> },
                  { label: "验收环境配置", value: <IdChip value={candidate.record.environment_ref.object_id} /> },
                  { label: "输入集摘要", value: <IdChip value={candidate.record.input_set.set_digest} /> },
                ]}
              />
              <div className="ch-row ch-row-wrap">
                {candidate.applicability.map((app, i) => {
                  const translatedReason = translateReasonCode(app.reason_code);
                  return (
                    <span className="ch-code-tag" key={i}>
                      证据 #{i + 1}：{translateApplicability(app.status)}
                      {translatedReason ? ` · ${translatedReason}` : ""}
                    </span>
                  );
                })}
              </div>
            </div>
          )}
        </div>

        <JsonDrawer value={view} title="查看完整正式验收报告 JSON" />
      </div>
    </details>
  );
}

export function VerificationLookupForm({
  canRead,
  loading,
  reportIdInput,
  setReportIdInput,
  activeReportId,
  history,
  onOpenReport,
}: {
  canRead: boolean;
  loading: boolean;
  reportIdInput: string;
  setReportIdInput: (value: string) => void;
  activeReportId?: string;
  history: string[];
  onOpenReport: (reportId: string) => void;
}) {
  return (
    <details className="ch-disclosure">
      <summary>
        <span>按报告 ID 手动查询其他报告</span>
        <IconChevronDown size={14} />
      </summary>
      <form
        className="ch-disclosure-body ch-stack-sm"
        onSubmit={e => { e.preventDefault(); onOpenReport(reportIdInput); }}
      >
        <div className="ch-row">
          <input
            className="ch-input ch-input-mono"
            aria-label="正式验收报告 ID"
            value={reportIdInput}
            onChange={e => setReportIdInput(e.target.value)}
            required
            maxLength={160}
            placeholder="输入报告 ID（例如 verification-...）"
          />
          <ActionButton
            type="submit"
            variant="primary"
            disabled={!canRead || loading || !reportIdInput.trim()}
          >
            <IconSearch size={13} />
            <span>{loading ? "查询中…" : "查询报告"}</span>
          </ActionButton>
        </div>
        {history.length > 0 && (
          <div className="ch-preset-row">
            <span className="ch-muted">最近查看：</span>
            {history.map(id => (
              <button
                key={id}
                type="button"
                className={`ch-preset-btn ch-mono ${activeReportId === id ? "active" : ""}`}
                onClick={() => { setReportIdInput(id); onOpenReport(id); }}
              >
                {shortenId(id, 14, 6)}
              </button>
            ))}
          </div>
        )}
      </form>
    </details>
  );
}
