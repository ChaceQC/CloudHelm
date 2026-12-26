import { useEffect, useState } from "react";
import { objectPath } from "../api";
import { amountPattern, type IncidentQueryResult, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import {
  INCIDENT_RESPONSE_ORIGIN_LABELS,
  INVESTIGATION_ACTION_LABELS,
} from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import "../styles/ops-settings.css";
import type {
  BudgetCurrency,
  IncidentRepairProgressView,
  IncidentView,
  InvestigationRequestedAction,
  InvestigationRunItemView,
  InvestigationView,
  ModelConfigCatalogView,
  PendingCommand,
  RestartListView,
} from "../types";
import type { Hub } from "../useHub";
import { MarkdownView } from "./MarkdownView";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";
import { ReadonlyRunCosts } from "./ReadonlyRunCosts";

export type Investigation = InvestigationView;

const INVESTIGATION_BUDGET_PRESETS = ["0.5", "1", "2", "5"] as const;

interface BaseIncidentScope {
  hub: Hub;
  nav: AppNavigation;
  incident: IncidentView;
  route: string;
  reload: number;
}

interface InvestigationProps extends BaseIncidentScope {
  canRequest: boolean;
  progress: IncidentRepairProgressView | undefined;
  onReview: (target: "restarts" | "rollback" | "repair" | "evidence" | "probes") => void;
  /** 父组件已拉取时直接透传，避免重复请求 /investigation；未传时自动回退拉取。 */
  investigation?: IncidentQueryResult<Investigation>;
  /** 父组件已拉取时直接透传，避免重复请求 /restarts。 */
  restarts?: IncidentQueryResult<RestartListView>;
  onInvestigationStarted?: () => void;
}

export function IncidentInvestigation(props: InvestigationProps) {
  const { hub, nav, route, reload, investigation, onReview } = props;
  const fallback = useIncidentQuery<Investigation>(hub, route + "/investigation", reload, investigation === undefined);
  const query = investigation ?? fallback;
  const { data, error, refreshError, reload: reloadInvestigation } = query;

  if (error && !data) {
    return (
      <ErrorNotice
        code={error}
        prefix="查询诊断报告失败"
        action={(
          <button type="button" className="ch-btn ch-btn-sm" onClick={reloadInvestigation}>
            重试
          </button>
        )}
      />
    );
  }
  if (!data) return <p className="ch-muted">正在查询诊断报告…</p>;

  const { report, run, reason_code, agent_summary, agent_requested_action, budget } = data;
  const { release_id, recommendation } = report;
  const historyItems = data.items ?? [];

  const diagSections: ReadonlyArray<{ label: string; lines: string[] }> = [
    { label: "证据", lines: report.evidence },
    { label: "推断", lines: report.inferences },
    { label: "待查事项", lines: report.unknowns },
    { label: "建议", lines: report.suggestions },
  ];

  const presetJumpCards: ReadonlyArray<{
    key: "evidence" | "probes" | "restarts" | "rollback" | "repair";
    title: string;
    desc: string;
    recommended?: boolean;
  }> = [
    {
      key: "evidence",
      title: "排查容器日志与指标",
      desc: "查看故障前后的脱敏日志、实时输出与 7 天突刺",
      recommended: recommendation === "inspect" || recommendation === "inspect_entry",
    },
    {
      key: "probes",
      title: "查看探针与通知记录",
      desc: "核对探针历史失败时间线与告警确认情况",
    },
    {
      key: "restarts",
      title: "核对并重启受影响服务",
      desc: "按原镜像重启异常服务并追踪节点上报",
      recommended: recommendation === "request_restart" || agent_requested_action === "request_restart",
    },
    {
      key: "rollback",
      title: "核对并回滚历史版本",
      desc: "前往环境部署页核对可回滚版本与数据库兼容性",
      recommended: recommendation === "request_rollback" || agent_requested_action === "request_rollback",
    },
    {
      key: "repair",
      title: "基于线上版本发起修复",
      desc: "核对当前提交并创建维护分支修复任务",
      recommended: recommendation === "request_repair" || agent_requested_action === "request_repair",
    },
  ];

  const recommendationIsAction =
    recommendation === "request_restart"
    || recommendation === "request_rollback"
    || recommendation === "request_repair";

  return (
    <>
      {refreshError && (
        <ErrorNotice
          tone="warn"
          code={refreshError}
          prefix="刷新诊断报告失败"
          action={(
            <button type="button" className="ch-btn ch-btn-sm" onClick={reloadInvestigation}>
              重试
            </button>
          )}
        />
      )}

      <section className="ch-card">
        <div className="ch-events-toolbar">
          <h3 className="ch-section-title">预设诊断</h3>
          <TimeText value={report.generated_at} />
          {release_id && <IdChip label="当时版本" value={release_id} onClick={() => nav.openRelease(release_id)} />}
        </div>

        <div className="ch-diag-grid">
          {diagSections.map(section => (
            <div className="ch-diag-card" key={section.label}>
              <div className="ch-diag-card-head">
                <span>{section.label}</span>
                <span className="ch-muted">{section.lines.length} 项</span>
              </div>
              {section.lines.length > 0 ? (
                <ul className="ch-diag-list">
                  {section.lines.map((line, index) => (
                    <li key={`${section.label}-${index}`}>
                      <MarkdownView content={line} />
                    </li>
                  ))}
                </ul>
              ) : (
                <span className="ch-muted" style={{ fontSize: 12 }}>暂无</span>
              )}
            </div>
          ))}
        </div>

        <div className="ch-preset-cards" aria-label="快捷排查与处置入口">
          {presetJumpCards.map(card => (
            <button
              key={card.key}
              type="button"
              className="ch-preset-card"
              onClick={() => onReview(card.key)}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 6, width: "100%", justifyContent: "space-between" }}>
                <strong>{card.title}</strong>
                {card.recommended && <StatusBadge value="info" label="推荐" />}
              </div>
              <span className="ch-preset-card-desc">{card.desc}</span>
            </button>
          ))}
        </div>

        {recommendation !== agent_requested_action && recommendationIsAction && (
          <ActionReview {...props} action={recommendation} fromAgent={false} />
        )}
      </section>

      <section className="ch-card" id="incident-investigation">
        <div className="ch-events-toolbar" aria-live="polite">
          <h3 className="ch-section-title">
            运维 Agent 调查{historyItems.length > 0 ? `（共 ${historyItems.length} 轮）` : ""}
          </h3>
          {run && <StatusBadge value={run.state} domain="run" />}
          {data.latest_response_id && <IdChip label="最新轮次" value={data.latest_response_id} />}
        </div>
        <p className="ch-muted" style={{ margin: 0 }}>
          运维 Agent 只读取故障资料并提出建议，可随时发起新一轮调查。同一故障的手动与自动调查共用首次设置的总预算。
        </p>

        {historyItems.length > 0 ? (
          <div className="ch-form-stack">
            {historyItems.map((item, idx) => (
              <InvestigationRoundCard
                key={item.response_id}
                item={item}
                roundNumber={historyItems.length - idx}
                isLatest={idx === 0 || item.response_id === data.latest_response_id}
                nav={nav}
              />
            ))}
          </div>
        ) : (
          <>
            {run && <ReadonlyRunCosts run={run} />}
            {agent_summary && (
              <Callout title="调查结论">
                <MarkdownView content={agent_summary} />
              </Callout>
            )}
            {!agent_summary && reason_code && <ErrorNotice tone="warn" prefix="调查结果" code={reason_code} />}
          </>
        )}

        {agent_requested_action && <ActionReview {...props} action={agent_requested_action} fromAgent />}
        {agent_summary && !agent_requested_action && (
          <p className="ch-muted" style={{ margin: 0 }}>最新一轮调查未提出重启、回滚或修复建议。</p>
        )}
        {!report.release_id && (
          <p className="ch-muted" style={{ margin: 0 }}>故障发生时未关联上线版本，可通过日志与指标排查。</p>
        )}
        {data.can_start && (
          <InvestigationForm
            {...props}
            budget={budget}
            hasHistory={historyItems.length > 0 || Boolean(budget)}
            onStarted={() => {
              reloadInvestigation();
              props.onInvestigationStarted?.();
            }}
          />
        )}
      </section>
    </>
  );
}

function InvestigationRoundCard({
  item,
  roundNumber,
  isLatest,
  nav,
}: {
  item: InvestigationRunItemView;
  roundNumber: number;
  isLatest: boolean;
  nav: AppNavigation;
}) {
  const state = item.run_state ?? item.run?.state ?? null;
  const body = (
    <div className="ch-form-stack" style={{ marginTop: 8 }}>
      <div className="ch-incident-meta">
        <IdChip label="处置" value={item.response_id} />
        <IdChip label="Run" value={item.run_id} />
        {item.release_id && (
          <IdChip label="版本" value={item.release_id} onClick={() => nav.openRelease(item.release_id!)} />
        )}
        <span>预算上限 {item.budget.amount} {item.budget.currency}</span>
        {item.created_by && <span>发起人 {item.created_by}</span>}
      </div>
      {item.run && <ReadonlyRunCosts run={item.run} />}
      {item.agent_summary && (
        <Callout title="本轮调查结论">
          <MarkdownView content={item.agent_summary} />
        </Callout>
      )}
      {!item.agent_summary && item.reason_code && (
        <ErrorNotice tone="warn" prefix="本轮调查结果" code={item.reason_code} />
      )}
    </div>
  );

  const header = (
    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", width: "100%" }}>
      <strong>第 {roundNumber} 轮调查</strong>
      <span className="ch-code-tag">{INCIDENT_RESPONSE_ORIGIN_LABELS[item.origin] ?? item.origin}</span>
      {state && <StatusBadge value={state} domain="run" />}
      {item.agent_requested_action && (
        <StatusBadge
          value="info"
          label={INVESTIGATION_ACTION_LABELS[item.agent_requested_action] ?? item.agent_requested_action}
        />
      )}
      <span className="ch-muted" style={{ marginLeft: "auto", fontSize: 12 }}>
        <TimeText value={item.created_at} />
      </span>
    </div>
  );

  if (isLatest) {
    return (
      <div className="ch-card-subtle">
        {header}
        {body}
      </div>
    );
  }

  return (
    <details className="ch-disclosure">
      <summary>{header}</summary>
      <div className="ch-disclosure-body">{body}</div>
    </details>
  );
}

function ActionReview(props: InvestigationProps & { action: InvestigationRequestedAction; fromAgent: boolean }) {
  const { action, fromAgent, canRequest, incident, progress, hub, onReview } = props;
  if (action === "request_restart") {
    const canMaintRestart = hub.can("maintenance.request") || hub.can("maintenance.approve");
    const restartReason = incident.status === "investigating"
      ? (canMaintRestart ? hub.whyCannot() : "当前账号没有环境维护申请或审批权限。")
      : "只有排查中的故障可以申请重启。";
    return (
      <RestartReview
        {...props}
        title={fromAgent ? "运维 Agent 建议重启服务" : "预设诊断建议核对重启条件"}
        reason={restartReason}
      />
    );
  }
  if (action === "request_rollback") {
    return (
      <Callout
        title={fromAgent ? "运维 Agent 建议回滚版本" : "预设诊断建议核对回滚条件"}
        action={(
          <ActionButton type="button" size="sm" onClick={() => onReview("rollback")}>
            前往环境核对回滚
          </ActionButton>
        )}
      >
        请前往环境部署页核对可回滚的历史版本与数据库迁移兼容性，再确认是否执行回滚。
      </Callout>
    );
  }
  const reason = canRequest ? hub.whyCannot() : "当前账号没有申请权限。";
  const title = fromAgent ? "运维 Agent 建议代码修复" : "预设诊断建议核对修复条件";
  const active = incident.status === "investigating" || incident.status === "observing";
  const blocked = active ? reason : "只有排查中或观察中的故障可以创建修复任务。";
  const repairCount = progress?.items?.length ?? (progress?.repair_task_id ? 1 : 0);
  const view = !progress || repairCount > 0;
  return (
    <Callout
      title={title}
      action={(view || !blocked) && (
        <ActionButton type="button" size="sm" onClick={() => onReview("repair")}>
          {view ? "查看修复与补充发起" : "定位修复处置"}
        </ActionButton>
      )}
    >
      {!progress ? "请在下方修复区块核对任务记录。" : repairCount > 0 ? (
        <>
          本次故障已创建 {repairCount} 条修复任务，可在下方查看进度或继续发起补充修复。
          {progress.repair_state && <StatusBadge value={progress.repair_state} domain="task" />}
        </>
      ) : blocked ?? "尚未创建修复任务，可直接在下方核对线上版本并发起修复。"}
    </Callout>
  );
}

const restartSummary = {
  pending: "待审批", approved: "待执行", issued: "待节点上报", unknown: "结果待核对",
  succeeded: "重启成功", not_started: "未开始重启", expired: "已过期", invalidated: "计划已失效",
};

function RestartReview({ hub, incident, reload, title, reason, restarts, onReview }:
  InvestigationProps & { title: string; reason?: string }) {
  const envRestartsRoute = `${objectPath(incident.project_id, "environments", incident.binding_id)}/restarts?incident_id=${encodeURIComponent(incident.incident_id)}`;
  const fallback = useIncidentQuery<RestartListView>(hub, envRestartsRoute, reload, restarts === undefined);
  const query = restarts ?? fallback;
  const { data, error, refreshError, reload: reloadRestarts } = query;
  if (!data && !error) return <Callout title={title}>正在查询重启申请…</Callout>;
  const latest = data?.items[0];
  const view = !data || !!latest;
  return (
    <Callout
      title={title}
      action={(view || !reason) && (
        <ActionButton type="button" size="sm" onClick={() => onReview("restarts")}>
          {view ? "定位重启记录" : "定位重启处置"}
        </ActionButton>
      )}
    >
      {error && !data ? (
        <ErrorNotice
          code={error}
          prefix="查询重启申请失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadRestarts}>重试</button>}
        />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {refreshError && (
            <ErrorNotice
              tone="warn"
              code={refreshError}
              prefix="刷新重启申请失败"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadRestarts}>重试</button>}
            />
          )}
          <div>
            {latest ? (
              <>本次故障最近的重启申请 <StatusBadge value={latest.status} label={restartSummary[latest.status]} domain="incident" /></>
            ) : (
              reason ?? "尚未提交重启申请，可直接在下方选择服务并申请重启。"
            )}
          </div>
        </div>
      )}
    </Callout>
  );
}

function InvestigationForm({
  hub,
  incident,
  route,
  reload,
  budget,
  hasHistory,
  onStarted,
}: BaseIncidentScope & { budget: Investigation["budget"]; hasHistory: boolean; onStarted?: () => void }) {
  const {
    data,
    error,
    refreshError,
    reload: reloadModels,
  } = useIncidentQuery<ModelConfigCatalogView>(
    hub,
    "/api/projects/" + encodeURIComponent(incident.project_id) + "/model-configs",
    reload,
  );
  const projectDefaultAmount = hub.snapshot?.project.automation?.incident_investigation_budget_amount;
  const projectDefaultCurrency = hub.snapshot?.project.automation?.default_budget_currency ?? "USD";

  const [choice, setChoice] = useState("");
  const [amount, setAmount] = useState(() => (
    projectDefaultAmount && Number(projectDefaultAmount) > 0 ? projectDefaultAmount : ""
  ));
  const startAction = useCommandAction(hub);
  const lockKey = `incident:${incident.incident_id}:start-investigation`;
  const starting = startAction.isRunning(lockKey);

  useEffect(() => {
    setChoice("");
    setAmount(projectDefaultAmount && Number(projectDefaultAmount) > 0 ? projectDefaultAmount : "");
    startAction.clearError();
  }, [incident.incident_id]);

  if (error && !data) {
    return (
      <ErrorNotice
        code={error}
        prefix="查询可用模型失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadModels}>重试</button>}
      />
    );
  }
  if (!data) return <p className="ch-muted">正在查询可用模型…</p>;

  const options = [...data.project_configs, ...data.global_configs].filter(c => c.enabled).flatMap(config =>
    config.models.map(model => ({
      key: JSON.stringify([config.config_id, model.model_id]), config, model,
      isDefault: config.config_id === data.effective_default?.config_id && model.model_id === data.effective_default.model_name,
    })));
  if (!options.length) return <p className="ch-muted">请先在模型配置中启用调查所需的模型。</p>;

  const selected = options.find(item => choice ? item.key === choice : item.isDefault);
  const pricing = selected?.model.pricing;
  const currency: BudgetCurrency = budget?.currency ?? pricing?.currency ?? projectDefaultCurrency;
  const currencySymbol = currency === "CNY" ? "¥" : "$";
  const reason = hub.whyCannot("incident.respond", lockKey) ?? hub.whyCannot("resource.read")
    ?? (!selected ? "请选择调查模型" : undefined)
    ?? (pricing?.basis === "unpriced" ? "请先补全模型价格" : undefined)
    ?? (pricing?.basis !== "free" && pricing?.currency !== currency ? "请选择与调查预算同币种的模型" : undefined);

  const activePending: PendingCommand | null = startAction.pendingConflict
    ? hub.pending.find(p => p.idempotency_key === startAction.pendingConflict?.idempotency_key) ?? null
    : null;
  const retryingPending = Boolean(activePending && hub.isBusy(`retry:${activePending.idempotency_key}`));

  const handleRetryPending = async () => {
    if (!activePending) return;
    const outcome = await hub.retry(activePending);
    if (outcome.ok) {
      startAction.clearError();
      onStarted?.();
    } else if (outcome.error) {
      startAction.setError(outcome.error);
    }
  };

  return (
    <form
      className="ch-form-stack"
      onSubmit={event => {
        event.preventDefault();
        if (!selected || reason || starting) return;
        void (async () => {
          const outcome = await startAction.run(
            route + "/investigation",
            {
              model_config_id: selected.config.config_id,
              model_name: selected.model.model_id,
              budget: budget ?? { amount: amount.trim(), currency },
            },
            "POST",
            { lockKey },
          );
          if (outcome.ok) {
            setAmount("");
            onStarted?.();
          }
        })();
      }}
    >
      {refreshError && (
        <ErrorNotice
          tone="warn"
          code={refreshError}
          prefix="刷新可用模型失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadModels}>重试</button>}
        />
      )}
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">调查模型</span>
          <select
            className="ch-select"
            value={selected?.key ?? ""}
            disabled={starting}
            onChange={e => setChoice(e.target.value)}
            required
          >
            <option value="">请选择模型</option>
            {options.map(({ key, config, model }) => (
              <option key={key} value={key}>
                {config.display_name} · {model.model_id} · {model.pricing.basis === "free" ? "免费" : model.pricing.currency}
              </option>
            ))}
          </select>
        </label>
        {!budget && (
          <div className="ch-field">
            <span className="ch-field-label">
              <span>调查总预算（{currency}）</span>
              <span className="ch-preset-row">
                {INVESTIGATION_BUDGET_PRESETS.map(preset => (
                  <button
                    key={preset}
                    type="button"
                    disabled={starting}
                    className={`ch-preset-btn ${amount.trim() === preset ? "active" : ""}`}
                    onClick={() => setAmount(preset)}
                  >
                    {currencySymbol}{preset}
                  </button>
                ))}
              </span>
            </span>
            <input
              name="amount"
              className="ch-input ch-input-mono"
              required
              disabled={starting}
              value={amount}
              onChange={e => setAmount(e.target.value)}
              placeholder="输入上限金额，例如 2"
              inputMode="decimal"
              maxLength={25}
              pattern={amountPattern}
              title="整数部分最多 16 位，小数部分最多 8 位"
            />
          </div>
        )}
      </div>
      {startAction.error && (
        <ErrorNotice
          code={startAction.error}
          prefix="启动调查失败"
          action={activePending ? (
            <ActionButton
              type="button"
              size="sm"
              disabled={retryingPending}
              onClick={() => { void handleRetryPending(); }}
            >
              {retryingPending ? "核对中…" : "核对结果"}
            </ActionButton>
          ) : undefined}
        />
      )}
      <div className="ch-btn-group">
        <ActionButton variant="primary" disabled={!!reason || starting} disabledReason={reason} type="submit">
          {starting ? "启动中…" : hasHistory ? "在原预算内发起新一轮调查" : "启动只读调查"}
        </ActionButton>
        {reason && <span className="ch-muted">{reason}</span>}
      </div>
    </form>
  );
}
