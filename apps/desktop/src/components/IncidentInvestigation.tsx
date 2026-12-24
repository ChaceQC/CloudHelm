import { useState } from "react";
import { amountPattern, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import type { BudgetCurrency, IncidentView, ModelConfigCatalogView } from "../types";
import type { Hub } from "../useHub";
import type { Progress } from "./IncidentRepair";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

type RequestedAction = "request_restart" | "request_repair";

interface Investigation {
  report: {
    release_id: string | null; generated_at: string;
    evidence: string[]; inferences: string[]; unknowns: string[]; suggestions: string[];
    recommendation: RequestedAction | "inspect" | "inspect_entry";
  };
  task_id: string | null; budget: { amount: string; currency: BudgetCurrency } | null;
  run_id: string | null; run_state: string | null; reason_code: string | null;
  agent_summary: string | null; agent_requested_action: RequestedAction | null; can_start: boolean;
}

interface BaseIncidentScope {
  hub: Hub;
  nav: AppNavigation;
  incident: IncidentView;
  route: string;
  reload: number;
}

interface InvestigationProps extends BaseIncidentScope {
  canRequest: boolean;
  progress: Progress | undefined;
  onReview: (tab: "restarts" | "repair") => void;
}

export function IncidentInvestigation(props: InvestigationProps) {
  const { hub, nav, route, reload } = props;
  const { data, error } = useIncidentQuery<Investigation>(hub, route + "/investigation", reload);
  if (error) return <ErrorNotice code={error} prefix="查询诊断报告失败" />;
  if (!data) return <p className="ch-muted">正在查询诊断报告…</p>;
  const { report, task_id, run_state, reason_code, agent_summary, agent_requested_action, budget } = data;
  const { release_id, recommendation } = report;
  return (
    <>
      <section className="ch-card">
        <div className="ch-events-toolbar">
          <h3 className="ch-section-title">预设诊断</h3>
          <TimeText value={report.generated_at} />
          {release_id && <IdChip label="当时版本" value={release_id} onClick={() => nav.openObject(release_id)} />}
        </div>
        {([["证据", report.evidence], ["推断", report.inferences],
          ["待查事项", report.unknowns], ["建议", report.suggestions]] as const).map(([label, lines]) => (
          <div key={label}>
            <strong>{label}</strong>
            {lines.length ? lines.map(line => <div key={line}>{line}</div>) : <div className="ch-muted">暂无</div>}
          </div>
        ))}
        {recommendation !== agent_requested_action && (recommendation === "request_restart" || recommendation === "request_repair") && (
          <ActionReview {...props} action={recommendation} fromAgent={false} />
        )}
      </section>
      <section className="ch-card">
        <h3 className="ch-section-title">运维 Agent 调查</h3>
        <p className="ch-muted">由运维 Agent 排查日志与指标并给出建议（单独计费）。</p>
        {task_id && (
          <KeyValueGrid items={[
            { label: "调查任务", value: <IdChip value={task_id} onClick={() => nav.openTask(task_id, "agent")} /> },
            { label: "调查总预算", value: budget && budget.amount + " " + budget.currency },
            { label: "最近一轮", value: <IdChip value={data.run_id} /> },
            { label: "运行进度", value: run_state ? <StatusBadge value={run_state} /> : "暂无记录" },
          ]} />
        )}
        {agent_summary && <Callout title="调查结论"><div style={{ whiteSpace: "pre-wrap" }}>{agent_summary}</div></Callout>}
        {agent_requested_action && <ActionReview {...props} action={agent_requested_action} fromAgent />}
        {agent_summary && !agent_requested_action && <p className="ch-muted">本轮调查未提出重启或修复申请。</p>}
        {!agent_summary && reason_code && <ErrorNotice tone="warn" prefix="调查结果" code={reason_code} />}
        {!report.release_id && <p className="ch-muted">故障发生时没有关联上线版本，可通过日志与指标人工排查。</p>}
        {data.can_start && <InvestigationForm {...props} budget={budget} />}
      </section>
    </>
  );
}

function ActionReview(props: InvestigationProps & { action: RequestedAction; fromAgent: boolean }) {
  const { action, fromAgent, canRequest, incident, progress, hub, onReview } = props;
  const reason = canRequest ? hub.whyCannot() : "当前账号没有申请权限。";
  if (action === "request_restart") {
    return (
      <RestartReview
        {...props}
        title={fromAgent ? "运维 Agent 申请重启服务" : "预设诊断建议核对重启条件"}
        reason={incident.status === "investigating" ? reason : "只有排查中的故障可以申请重启。"}
      />
    );
  }
  const title = fromAgent ? "运维 Agent 申请代码修复" : "预设诊断建议核对修复条件";
  const active = incident.status === "investigating" || incident.status === "observing";
  const blocked = active ? reason : "只有排查中或观察中的故障可以创建修复任务。";
  const view = !progress || !!progress.repair_task_id;
  return (
    <Callout
      title={title}
      action={(view || !blocked) && (
        <ActionButton type="button" size="sm" onClick={() => onReview("repair")}>
          {view ? "查看修复记录" : "前往核对修复条件"}
        </ActionButton>
      )}
    >
      {!progress ? "请在重启与修复页核对任务记录。" : progress.repair_task_id ? (
        <>本次故障已有修复任务。{progress.repair_state && <StatusBadge value={progress.repair_state} />}</>
      ) : blocked ?? "尚未创建修复任务。请核对线上版本并填写验收要求后再提交。"}
    </Callout>
  );
}

const restartSummary = {
  pending: "待审批", approved: "待执行", issued: "待节点上报", unknown: "结果待核对",
  succeeded: "重启成功", not_started: "未开始重启", expired: "已过期", invalidated: "计划已失效",
};

function RestartReview({ hub, route, reload, title, reason, onReview }:
  InvestigationProps & { title: string; reason?: string }) {
  const { data, error } = useIncidentQuery<{ items: { status: keyof typeof restartSummary }[] }>(hub, route + "/restarts", reload);
  if (!data && !error) return <Callout title={title}>正在查询重启申请…</Callout>;
  const latest = data?.items[0];
  const view = !data || !!latest;
  return (
    <Callout
      title={title}
      action={(view || !reason) && (
        <ActionButton type="button" size="sm" onClick={() => onReview("restarts")}>
          {view ? "查看重启记录" : "前往核对重启条件"}
        </ActionButton>
      )}
    >
      {error ? <ErrorNotice code={error} prefix="查询重启申请失败" />
        : latest ? <>本次故障最近的重启申请 <StatusBadge value={latest.status} label={restartSummary[latest.status]} /></>
        : reason ?? "尚未提交重启申请。请核对目标服务状态和重启影响，再决定是否申请。"}
    </Callout>
  );
}

function InvestigationForm({ hub, incident, route, reload, budget }: BaseIncidentScope & { budget: Investigation["budget"] }) {
  const { data, error } = useIncidentQuery<ModelConfigCatalogView>(hub,
    "/api/projects/" + encodeURIComponent(incident.project_id) + "/model-configs", reload);
  const [choice, setChoice] = useState("");
  if (error) return <ErrorNotice code={error} prefix="查询可用模型失败" />;
  if (!data) return <p className="ch-muted">正在查询可用模型…</p>;
  const options = [...data.project_configs, ...data.global_configs].filter(c => c.enabled).flatMap(config =>
    config.models.map(model => ({
      key: JSON.stringify([config.config_id, model.model_id]), config, model,
      isDefault: config.config_id === data.effective_default?.config_id && model.model_id === data.effective_default.model_name,
    })));
  if (!options.length) return <p className="ch-muted">请先在模型配置中启用调查所需的模型。</p>;
  const selected = options.find(item => choice ? item.key === choice : item.isDefault);
  const pricing = selected?.model.pricing;
  const currency = budget?.currency ?? pricing?.currency;
  const reason = hub.whyCannot() ?? (!selected ? "请选择调查模型" : pricing?.basis === "unpriced"
    ? "请先补全模型价格" : pricing?.basis !== "free" && pricing?.currency !== currency ? "请选择与调查预算同币种的模型" : undefined);
  return (
    <form className="ch-form-stack" onSubmit={event => {
      event.preventDefault();
      if (!selected) return;
      const form = new FormData(event.currentTarget);
      void hub.command(route + "/investigation", {
        model_config_id: selected.config.config_id, model_name: selected.model.model_id,
        budget: budget ?? { amount: form.get("amount"), currency },
      });
    }}>
      <div className="ch-kv-grid">
        <label className="ch-field">
          <span className="ch-field-label">调查模型</span>
          <select className="ch-select" value={selected?.key ?? ""} onChange={e => setChoice(e.target.value)} required>
            <option value="">请选择模型</option>
            {options.map(({ key, config, model }) => (
              <option key={key} value={key}>
                {config.display_name} · {model.model_id} · {model.pricing.basis === "free" ? "免费" : model.pricing.currency}
              </option>
            ))}
          </select>
        </label>
        {!budget && (
          <label className="ch-field">
            <span className="ch-field-label">调查总预算 {currency}</span>
            <input
              key={currency}
              name="amount"
              className="ch-input"
              required
              inputMode="decimal"
              maxLength={25}
              pattern={amountPattern}
              title="整数部分最多 16 位，小数部分最多 8 位"
            />
          </label>
        )}
      </div>
      <div className="ch-btn-group">
        <ActionButton variant="primary" disabled={!!reason} disabledReason={reason} type="submit">
          {budget ? "在原预算内再调查一轮" : "启动只读调查"}
        </ActionButton>
        {reason && <span className="ch-muted">{reason}</span>}
      </div>
    </form>
  );
}
