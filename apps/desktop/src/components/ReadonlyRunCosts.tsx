import type { ReadonlyAgentRunDetail } from "../agent-contract.generated";
import { serviceTierLabel } from "../lib/modelOptions";
import { IconChevronDown } from "./Icons";
import { IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export function ReadonlyRunCosts({ run }: { run: ReadonlyAgentRunDetail }) {
  const { budget, requests } = run;
  const { currency, known_calculated_cost, known_billed_cost } = budget;
  return (
    <div className="ch-field">
      <div className="ch-btn-group">
        <IdChip label="只读会话" value={run.session_id} />
        <IdChip label="本轮运行" value={run.run_id} />
        <TimeText value={run.created_at} />
      </div>
      <details className="ch-disclosure">
        <summary>
          {run.incident_id ? "调查总预算" : "分析预算"} {budget.budget_limit} {currency}
          {" · "}剩余 {budget.remaining_budget} {currency} · 本轮 {run.request_count} 次请求
          <IconChevronDown size={14} />
        </summary>
        <div className="ch-disclosure-body ch-field">
          <KeyValueGrid items={[
            { label: "已占额度", value: `${budget.effective_budget_cost} ${currency}` },
            { label: "已知计算费用", value: known_calculated_cost === null ? "暂无数据" : `${known_calculated_cost} ${currency}` },
            { label: "同币种账单合计", value: known_billed_cost === null ? "暂无数据" : `${known_billed_cost} ${currency}` },
            { label: "待核对请求预留", value: `${budget.unknown_reserved_cost} ${currency}（${budget.unknown_request_count} 笔）` },
          ]} />
          <strong>本轮模型请求</strong>
          {!requests.length && <span className="ch-muted">本轮暂无模型请求记录</span>}
          {requests.map(req => (
            <div className="ch-card-subtle ch-field" key={req.request_record_id}>
              <div className="ch-btn-group">
                <IdChip label="请求" value={req.request_record_id} />
                <StatusBadge value={req.state} />
                {req.model_name && <code>{req.model_name}</code>}
                {req.service_tier && <span className="ch-code-tag">{serviceTierLabel(req.service_tier)}</span>}
              </div>
              <div>Token 用量 · 输入 {req.input_tokens ?? "未知"} · 其中缓存 {req.cached_input_tokens ?? "未知"} · 输出 {req.output_tokens ?? "未知"}</div>
              <div>预留 {req.reserved_cost} {currency} · 计算费用 {req.calculated_cost === null ? "待核对" : `${req.calculated_cost} ${currency}`}</div>
              <div>账单金额 {req.billed_amount === null ? "待核对" : `${req.billed_amount} ${req.billed_currency ?? "（币种待核对）"}`}</div>
              {req.reconciliation_evidence_ref && <div><IdChip label="核对依据" value={req.reconciliation_evidence_ref} /></div>}
            </div>
          ))}
          {run.truncated && <span className="ch-field-hint">这里只显示部分运行记录。</span>}
        </div>
      </details>
    </div>
  );
}
