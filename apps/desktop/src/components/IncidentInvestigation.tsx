import { useEffect, useState } from "react";
import { objectPath } from "../api";
import type { ReadonlyAgentRunDetail } from "../hub-contract.generated";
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
import { resolveRestartStatus, RESTART_STATUS_LABELS } from "./incident-detail/restartStatus";
import { MarkdownView } from "./MarkdownView";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";
import { ReadonlyRunCosts } from "./ReadonlyRunCosts";

export type Investigation = InvestigationView;

const INVESTIGATION_BUDGET_PRESETS = ["0.5", "1", "2", "5"] as const;
const DECIMAL_SCALE = 8;
const DECIMAL_FACTOR = 10n ** BigInt(DECIMAL_SCALE);

function parseScaledDecimal(raw: string): bigint | null {
  const trimmed = raw.trim();
  if (!/^-?\d+(?:\.\d+)?$/.test(trimmed)) return null;
  const neg = trimmed.startsWith("-");
  const unsigned = neg ? trimmed.slice(1) : trimmed;
  const [intPart, fracPart = ""] = unsigned.split(".");
  const paddedFrac = (fracPart + "0".repeat(DECIMAL_SCALE)).slice(0, DECIMAL_SCALE);
  const value = BigInt(intPart) * DECIMAL_FACTOR + BigInt(paddedFrac);
  return neg ? -value : value;
}

function formatScaledDecimal(value: bigint): string {
  const neg = value < 0n;
  const abs = neg ? -value : value;
  const intPart = abs / DECIMAL_FACTOR;
  const fracRaw = String(abs % DECIMAL_FACTOR).padStart(DECIMAL_SCALE, "0").replace(/0+$/, "");
  const formatted = fracRaw ? `${intPart}.${fracRaw}` : String(intPart);
  return neg ? `-${formatted}` : formatted;
}

function summarizeRunUsage(run: ReadonlyAgentRunDetail) {
  let inputTokens = 0;
  let outputTokens = 0;
  let cachedInputTokens = 0;
  let knownInputCount = 0;
  let knownOutputCount = 0;
  let knownCachedCount = 0;
  let missingTokenCount = 0;
  let costSum = 0n;
  let knownCostCount = 0;
  let missingCostCount = 0;

  for (const req of run.requests) {
    if (typeof req.input_tokens === "number") {
      inputTokens += req.input_tokens;
      knownInputCount += 1;
    }
    if (typeof req.output_tokens === "number") {
      outputTokens += req.output_tokens;
      knownOutputCount += 1;
    }
    if (typeof req.cached_input_tokens === "number") {
      cachedInputTokens += req.cached_input_tokens;
      knownCachedCount += 1;
    }
    if (req.input_tokens == null || req.output_tokens == null) {
      missingTokenCount += 1;
    }
    if (req.calculated_cost !== null) {
      const scaled = parseScaledDecimal(req.calculated_cost);
      if (scaled !== null) {
        costSum += scaled;
        knownCostCount += 1;
      } else {
        missingCostCount += 1;
      }
    } else {
      missingCostCount += 1;
    }
  }

  const running = run.state === "queued" || run.state === "running";
  const currency = run.budget.currency;
  const inputLabel = knownInputCount > 0
    ? inputTokens.toLocaleString("zh-CN")
    : running ? "执行中，待回报" : "未知（待核对）";
  const outputLabel = knownOutputCount > 0
    ? outputTokens.toLocaleString("zh-CN")
    : running ? "执行中，待回报" : "未知（待核对）";

  let costLabel: string;
  if (knownCostCount > 0) {
    const base = `${formatScaledDecimal(costSum)} ${currency}`;
    costLabel = missingCostCount > 0 ? `${base}（另有 ${missingCostCount} 笔待核对）` : base;
  } else if (run.budget.known_calculated_cost !== null && run.requests.length === 0) {
    costLabel = `${run.budget.known_calculated_cost} ${currency}`;
  } else {
    costLabel = running ? "执行中，结束后按实际用量结算" : "待核对";
  }

  return {
    inputLabel,
    outputLabel,
    cachedInputTokens,
    showCached: knownCachedCount > 0 && cachedInputTokens > 0,
    missingTokenCount,
    costLabel,
    currency,
    remainingBudget: run.budget.remaining_budget,
    budgetLimit: run.budget.budget_limit,
  };
}

function InvestigationUsageSummary({ run }: { run: ReadonlyAgentRunDetail }) {
  const usage = summarizeRunUsage(run);

  return (
    <div className="ch-card-subtle ch-stack-xs">
      <KeyValueGrid items={[
        {
          label: "本轮 Token 用量",
          value: (
            <span className="ch-mono">
              输入 {usage.inputLabel} / 输出 {usage.outputLabel}
              {usage.showCached && <> · 缓存命中 {usage.cachedInputTokens.toLocaleString("zh-CN")}</>}
              {usage.missingTokenCount > 0 && run.requests.length > 0 && (
                <span className="ch-field-hint">（{usage.missingTokenCount} 笔待核对）</span>
              )}
            </span>
          ),
        },
        {
          label: "本轮实际计算费用",
          value: <span className="ch-mono">{usage.costLabel}</span>,
        },
        {
          label: "调查预算剩余",
          value: (
            <span className="ch-mono">
              {usage.remainingBudget} {usage.currency}
              {usage.budgetLimit ? ` / 上限 ${usage.budgetLimit} ${usage.currency}` : ""}
            </span>
          ),
        },
      ]} />
      <p className="ch-field-hint">
        发起调查前会按单次上限预扣预算，调查结束后按实际用量结算并退还差额。
      </p>
    </div>
  );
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
  progress: IncidentRepairProgressView | undefined;
  onReview: (target: "restarts" | "rollback" | "repair" | "evidence" | "probes") => void;
  investigation?: IncidentQueryResult<Investigation>;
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
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadInvestigation}>重试</button>}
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
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadInvestigation}>重试</button>}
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
                <span className="ch-field-hint">暂无</span>
              )}
            </div>
          ))}
        </div>

        <div className="ch-preset-cards" aria-label="快捷排查与处置入口">
          {presetJumpCards.map(card => (
            <button key={card.key} type="button" className="ch-preset-card" onClick={() => onReview(card.key)}>
              <div className="ch-row-between ch-w-full">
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
        <p className="ch-muted">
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
            {run && <InvestigationUsageSummary run={run} />}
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
          <p className="ch-muted">最新一轮调查未提出重启、回滚或修复建议。</p>
        )}
        {!report.release_id && (
          <p className="ch-muted">故障发生时未关联上线版本，可通过日志与指标排查。</p>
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
    <div className="ch-form-stack ch-mt-sm">
      <div className="ch-incident-meta">
        <IdChip label="处置" value={item.response_id} />
        <IdChip label="Run" value={item.run_id} />
        {item.release_id && (
          <IdChip label="版本" value={item.release_id} onClick={() => nav.openRelease(item.release_id!)} />
        )}
        <span>预算上限 {item.budget.amount} {item.budget.currency}</span>
        {item.created_by && <span>发起人 {item.created_by}</span>}
      </div>
      {item.run && <InvestigationUsageSummary run={item.run} />}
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
    <div className="ch-row ch-row-wrap ch-w-full">
      <strong>第 {roundNumber} 轮调查</strong>
      <span className="ch-code-tag">{INCIDENT_RESPONSE_ORIGIN_LABELS[item.origin] ?? item.origin}</span>
      {state && <StatusBadge value={state} domain="run" />}
      {item.agent_requested_action && (
        <StatusBadge
          value="info"
          label={INVESTIGATION_ACTION_LABELS[item.agent_requested_action] ?? item.agent_requested_action}
        />
      )}
      <span className="ch-field-hint ch-ml-auto">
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

function RestartReview({ hub, incident, reload, title, reason, restarts, onReview }:
  InvestigationProps & { title: string; reason?: string }) {
  const envRestartsRoute = `${objectPath(incident.project_id, "environments", incident.binding_id)}/restarts?incident_id=${encodeURIComponent(incident.incident_id)}`;
  const fallback = useIncidentQuery<RestartListView>(hub, envRestartsRoute, reload, restarts === undefined);
  const query = restarts ?? fallback;
  const { data, error, refreshError, reload: reloadRestarts } = query;
  if (!data && !error) return <Callout title={title}>正在查询重启申请…</Callout>;
  const latest = data?.items[0];
  const latestStatus = latest ? resolveRestartStatus(latest) : null;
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
        <div className="ch-stack-xs">
          {refreshError && (
            <ErrorNotice
              tone="warn"
              code={refreshError}
              prefix="刷新重启申请失败"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadRestarts}>重试</button>}
            />
          )}
          <div>
            {latest && latestStatus ? (
              <>
                本次故障最近的重启申请{" "}
                <StatusBadge
                  value={latestStatus}
                  label={RESTART_STATUS_LABELS[latestStatus]}
                  domain="operation"
                />
              </>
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
  const projectDefaultAmount = hub.project?.automation?.incident_investigation_budget_amount;
  const projectDefaultCurrency = hub.project?.automation?.default_budget_currency ?? "USD";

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
      <p className="ch-field-hint">
        发起调查前会按单次上限预扣预算，调查结束后按实际用量结算并退还差额。
      </p>
      {startAction.error && (
        <ErrorNotice
          code={startAction.error}
          prefix="启动调查失败"
          action={activePending ? (
            <ActionButton type="button" size="sm" disabled={retryingPending} onClick={() => { void handleRetryPending(); }}>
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
