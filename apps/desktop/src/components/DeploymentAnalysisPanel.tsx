import { useEffect, useId, useMemo, useState } from "react";
import { codeOf, objectPath, sessionChanged, taskPath } from "../api";
import { formatLocalTime, shortenId } from "../lib/format";
import { apiProtocolLabel, serviceTierLabel } from "../lib/modelOptions";
import { statusInfo } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import type {
  EngineeringRef, EnvironmentListView, EnvironmentView, ModelConfigCatalogView, ModelConfigView,
} from "../types";
import type { Hub } from "../useHub";
import type { AnalysisDetail, AnalysisList, AnalysisStarted } from "./deploymentAnalysis";
import { BudgetFields, validAmount, type DeploymentBudget } from "./DeploymentFields";
import { DeploymentReview } from "./DeploymentReview";
import { IconChevronDown, IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge } from "./Primitives";

export function DeploymentAnalysisPanel({ hub, projectId, sourceObjectId, commit, directories }: {
  hub: Hub;
  projectId: string;
  sourceObjectId: string;
  commit: string;
  directories: string[];
}) {
  const route = objectPath(projectId, "deployment-analyses", "").slice(0, -1);
  const [open, setOpen] = useState(false);
  const [revision, setRevision] = useState(0);
  const [list, setList] = useState<AnalysisList>();
  const [error, setError] = useState("");
  const [catalog, setCatalog] = useState<ModelConfigCatalogView | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState("");
  const [environments, setEnvironments] = useState<EnvironmentView[]>([]);
  const [envLoading, setEnvLoading] = useState(false);
  const [envError, setEnvError] = useState("");
  const [selected, setSelected] = useState("");
  const refresh = () => setRevision(n => n + 1);

  useEffect(() => {
    if (!open) return;
    let active = true;
    setError("");
    void hub.query<AnalysisList>(route, () => active).then(setList, reason => {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    });

    setCatalogLoading(true);
    setCatalogError("");
    void hub.query<ModelConfigCatalogView>(
      `/api/projects/${encodeURIComponent(projectId)}/model-configs`,
      () => active,
    ).then(
      value => {
        if (!active) return;
        setCatalog(value);
        setCatalogLoading(false);
      },
      reason => {
        if (!active) return;
        setCatalogLoading(false);
        if (!sessionChanged(reason)) setCatalogError(codeOf(reason));
      },
    );

    setEnvLoading(true);
    setEnvError("");
    void hub.query<EnvironmentListView>(
      `/api/projects/${encodeURIComponent(projectId)}/environments`,
      () => active,
    ).then(
      value => {
        if (!active) return;
        setEnvironments(value.items ?? []);
        setEnvLoading(false);
      },
      reason => {
        if (!active) return;
        setEnvLoading(false);
        if (!sessionChanged(reason)) setEnvError(codeOf(reason));
      },
    );

    return () => { active = false; };
  }, [open, projectId, route, revision]);

  const source = list?.sources.find(ref => ref.object_id === sourceObjectId && ref.revision === commit);
  const history = list?.items.filter(item => item.source_ref.object_id === sourceObjectId) ?? [];
  return (
    <details className="ch-disclosure" onToggle={e => setOpen(e.currentTarget.open)}
      onKeyDown={e => {
        if (e.key === "Enter" && e.target instanceof HTMLInputElement) e.preventDefault();
      }}>
      <summary>AI 部署分析与历史记录<IconChevronDown size={14} /></summary>
      <div className="ch-disclosure-body ch-section" style={{ fontSize: "var(--text-sm)" }}>
        <div className="ch-section-head">
          <IdChip label="所选提交" value={commit} />
          <button type="button" className="ch-preset-btn" onClick={refresh}>
            <IconRefresh size={11} /> 刷新记录
          </button>
        </div>
        {error && <ErrorNotice code={error} prefix="读取分析记录失败" />}
        {!list && !error && <span className="ch-muted">正在查询已登记的提交和分析记录…</span>}
        {(history.length > 0 || selected) && (
          <select aria-label="查看部署分析" className="ch-select ch-select-sm" value={selected}
            onChange={e => setSelected(e.target.value)}>
            <option value="">发起新分析 · 另有 {history.length} 条记录可查看</option>
            {selected && !history.some(item => item.analysis_id === selected) && (
              <option value={selected}>已受理 · {shortenId(selected)}</option>
            )}
            {history.map(item => (
              <option key={item.analysis_id} value={item.analysis_id}>
                {formatLocalTime(item.created_at)} · {item.source_ref.revision.slice(0, 8)} · {item.app_directory} · {item.reason.slice(0, 24)}
              </option>
            ))}
          </select>
        )}
        {selected ? (
          <AnalysisRecord key={selected} hub={hub} route={route + "/" + encodeURIComponent(selected)}
            open={open} revision={revision} source={source} refresh={refresh} />
        ) : source ? (
          <StartAnalysis
            hub={hub}
            route={route}
            source={source}
            directories={directories}
            catalog={catalog}
            catalogLoading={catalogLoading}
            catalogError={catalogError}
            environments={environments}
            envLoading={envLoading}
            envError={envError}
            onStarted={id => { setSelected(id); refresh(); }}
          />
        ) : list && <span className="ch-muted">未找到该提交的源码登记，请刷新或重新选择。</span>}
      </div>
    </details>
  );
}

function StartAnalysis({
  hub,
  route,
  source,
  directories,
  catalog,
  catalogLoading,
  catalogError,
  environments,
  envLoading,
  envError,
  onStarted,
}: {
  hub: Hub;
  route: string;
  source: EngineeringRef;
  directories: string[];
  catalog: ModelConfigCatalogView | null;
  catalogLoading: boolean;
  catalogError: string;
  environments: EnvironmentView[];
  envLoading: boolean;
  envError: string;
  onStarted: (id: string) => void;
}) {
  const directoryId = useId();
  const [directory, setDirectory] = useState(".");
  const [reason, setReason] = useState("");
  const [binding, setBinding] = useState("");
  const [resultId, setResultId] = useState("");
  const [selectedConfigId, setSelectedConfigId] = useState("");
  const [selectedModelName, setSelectedModelName] = useState("");
  const [maxTokens, setMaxTokens] = useState("4096");
  const [budget, setBudget] = useState<DeploymentBudget>({
    amount: "", currency: hub.snapshot?.project.automation?.default_budget_currency ?? "USD",
  });
  const startAction = useCommandAction(hub);
  const startLockKey = `deployment-analysis:${route}:start`;
  const starting = startAction.isRunning("start");
  const startPending = startAction.pendingConflict
    && hub.pending.some(p => p.idempotency_key === startAction.pendingConflict?.idempotency_key)
    ? startAction.pendingConflict
    : null;

  const availableConfigs = useMemo<ModelConfigView[]>(() => {
    if (!catalog) return [];
    return [
      ...catalog.project_configs.filter(item => item.enabled),
      ...catalog.global_configs.filter(item => item.enabled),
    ];
  }, [catalog]);

  useEffect(() => {
    if (!catalog) return;
    if (selectedConfigId && availableConfigs.some(item => item.config_id === selectedConfigId)) return;
    if (catalog.effective_default && availableConfigs.some(item => item.config_id === catalog.effective_default?.config_id)) {
      setSelectedConfigId(catalog.effective_default.config_id);
      setSelectedModelName(catalog.effective_default.model_name);
    } else if (availableConfigs[0]) {
      setSelectedConfigId(availableConfigs[0].config_id);
      setSelectedModelName(availableConfigs[0].default_model_name);
    }
  }, [catalog, availableConfigs, selectedConfigId]);

  const selectedConfig = useMemo(
    () => availableConfigs.find(item => item.config_id === selectedConfigId) ?? availableConfigs[0] ?? null,
    [availableConfigs, selectedConfigId],
  );

  const selectedModel = useMemo(
    () => selectedConfig?.models.find(item => item.model_id === selectedModelName) ?? selectedConfig?.models[0] ?? null,
    [selectedConfig, selectedModelName],
  );

  useEffect(() => {
    if (!selectedModel) return;
    const numeric = Number(maxTokens);
    if (Number.isFinite(numeric) && numeric > selectedModel.max_output_tokens) {
      setMaxTokens(String(selectedModel.max_output_tokens));
    }
  }, [selectedModel?.model_id, selectedModel?.max_output_tokens]);

  const maxOutputLimit = selectedModel?.max_output_tokens ?? 1000000;
  const currencyMismatch = Boolean(
    selectedModel
    && (selectedModel.pricing.basis === "custom" || selectedModel.pricing.basis === "official_snapshot")
    && selectedModel.pricing.currency !== budget.currency,
  );

  const disabled = hub.whyCannot("task.command", startLockKey) ?? hub.whyCannot("operation.query") ?? hub.whyCannot("fact.archive")
    ?? (catalogLoading ? "正在加载模型配置…" : undefined)
    ?? (!selectedConfig || !selectedModel ? "请先在「模型配置」中启用至少一个模型" : undefined)
    ?? (currencyMismatch ? "所选模型计价币种与分析预算币种不一致" : undefined)
    ?? (!Number.isInteger(+maxTokens) || +maxTokens < 1 || +maxTokens > maxOutputLimit ? "请填写有效的输出上限" : undefined)
    ?? (!directory.trim() || !reason.trim() || !validAmount(budget.amount) ? "请填写应用目录、分析原因和预算" : undefined);

  async function start() {
    if (!selectedConfig || !selectedModel || starting) return;
    const result = await startAction.run(
      route,
      {
        source_ref: source, app_directory: directory.trim(), reason: reason.trim(), budget,
        binding_id: binding || null, result_id: resultId.trim() || null,
        max_output_tokens: Number(maxTokens),
        model_config_id: selectedConfig.config_id,
        model_name: selectedModel.model_id,
      },
      "POST",
      { actionKey: "start", lockKey: startLockKey },
    );
    if (result.ok && result.receipt) onStarted((result.receipt.result as AnalysisStarted).analysis_id);
  }

  return (
    <>
      <label className="ch-field">
        <span className="ch-field-label">应用目录（. 表示仓库根目录）</span>
        <input className="ch-input ch-input-sm ch-input-mono" list={directoryId} value={directory}
          onChange={e => setDirectory(e.target.value)} />
        <datalist id={directoryId}>
          {directories.map(dir => <option key={dir} value={dir} />)}
        </datalist>
      </label>
      <label className="ch-field">
        <span className="ch-field-label">分析原因</span>
        <textarea className="ch-textarea" rows={2} value={reason} maxLength={1024}
          placeholder="希望确认哪些部署要求或缺失文件？" onChange={e => setReason(e.target.value)} />
      </label>

      <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <strong style={{ fontSize: 12 }}>分析所用模型（默认跟随项目生效默认模型）</strong>
        {catalogLoading ? (
          <span className="ch-muted">正在加载项目与全局模型配置…</span>
        ) : catalogError ? (
          <ErrorNotice code={catalogError} prefix="读取模型配置失败" />
        ) : availableConfigs.length === 0 ? (
          <Callout tone="warn">
            当前尚无已启用的项目级或全局模型配置，请先在「模型配置」中添加并启用后再发起分析。
          </Callout>
        ) : (
          <>
            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">模型配置</span>
                <select
                  aria-label="部署分析模型配置"
                  className="ch-select ch-select-sm"
                  value={selectedConfig?.config_id ?? ""}
                  onChange={e => {
                    const nextCfg = availableConfigs.find(item => item.config_id === e.target.value);
                    setSelectedConfigId(e.target.value);
                    if (nextCfg) setSelectedModelName(nextCfg.default_model_name);
                  }}
                >
                  {availableConfigs.map(cfg => (
                    <option key={cfg.config_id} value={cfg.config_id}>
                      [{cfg.scope_kind === "project" ? "项目级" : "全局"}] {cfg.display_name} ({cfg.config_id})
                    </option>
                  ))}
                </select>
              </label>
              <label className="ch-field">
                <span className="ch-field-label">选用模型</span>
                <select
                  aria-label="部署分析选用模型"
                  className="ch-select ch-select-sm"
                  value={selectedModel?.model_id ?? ""}
                  onChange={e => setSelectedModelName(e.target.value)}
                >
                  {(selectedConfig?.models ?? []).map(model => (
                    <option key={model.model_id} value={model.model_id}>
                      {model.display_name ? `${model.display_name} (${model.model_id})` : model.model_id}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {selectedConfig && selectedModel && (
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap", fontSize: 12 }}>
                <span className="ch-code-tag">{apiProtocolLabel(selectedConfig.api_protocol)}</span>
                <span className="ch-code-tag">上限 {selectedModel.max_output_tokens.toLocaleString()} tok</span>
              </div>
            )}
            {currencyMismatch && selectedModel && (
              <Callout tone="warn">
                所选模型按 <strong>{selectedModel.pricing.currency}</strong> 计价，但分析预算币种为 <strong>{budget.currency}</strong>，请调整预算币种或改选模型。
              </Callout>
            )}
          </>
        )}
      </div>

      <label className="ch-field">
        <span className="ch-field-label">核对目标环境（可选）</span>
        <select
          aria-label="核对目标环境"
          className="ch-select ch-select-sm"
          value={binding}
          disabled={envLoading}
          onChange={e => setBinding(e.target.value)}
        >
          <option value="">不核对目标环境</option>
          {environments.map(env => {
            const id = env.value?.binding_id || env.object_id;
            const envName = env.value?.environment_id || shortenId(id);
            const ns = env.value?.namespace ? ` / ${env.value.namespace}` : "";
            const target = env.value?.target_id ? ` · 节点 ${shortenId(env.value.target_id)}` : "";
            return (
              <option key={id} value={id}>
                {envName}{ns}{target}（{shortenId(id)}）
              </option>
            );
          })}
        </select>
        {envError && <span className="ch-field-hint">读取环境列表失败（{envError}），可刷新重试或选择不核对目标环境。</span>}
      </label>
      <label className="ch-field">
        <span className="ch-field-label">构建操作、验收报告、部署计划或部署操作编号（可选）</span>
        <input className="ch-input ch-input-sm" value={resultId} onChange={e => setResultId(e.target.value.trim())}
          placeholder="诊断失败时粘贴本项目的编号" />
      </label>
      <BudgetFields label="分析预算上限" value={budget} onChange={setBudget} />
      <label className="ch-field">
        <span className="ch-field-label">本轮输出上限（含推理和多次工具调用，上限 {maxOutputLimit.toLocaleString()} token）</span>
        <input className="ch-input ch-input-sm" type="number" min={1} max={maxOutputLimit} value={maxTokens}
          onChange={e => setMaxTokens(e.target.value)} />
      </label>
      {startAction.error && (
        <ErrorNotice
          code={startAction.error}
          prefix="发起分析失败"
          action={startPending ? (
            <ActionButton
              size="sm"
              disabled={!hub.connectedLive || hub.isBusy(`retry:${startPending.idempotency_key}`)}
              disabledReason={hub.whyCannot(undefined, `retry:${startPending.idempotency_key}`)}
              onClick={() => {
                void hub.retry(startPending).then(res => {
                  if (res.ok && res.receipt) {
                    startAction.clearError();
                    onStarted((res.receipt.result as AnalysisStarted).analysis_id);
                  } else if (res.error) {
                    startAction.setError(res.error);
                  }
                });
              }}
            >
              {hub.isBusy(`retry:${startPending.idempotency_key}`) ? "正在核对…" : "核对结果"}
            </ActionButton>
          ) : undefined}
        />
      )}
      <div>
        <ActionButton type="button" variant="primary" size="sm" disabled={!!disabled || starting} disabledReason={disabled}
          onClick={() => void start()}>{starting ? "正在发起…" : "开始 AI 分析"}</ActionButton>
      </div>
    </>
  );
}

function AnalysisRecord({ hub, route, open, revision, source, refresh }: {
  hub: Hub;
  route: string;
  open: boolean;
  revision: number;
  source?: EngineeringRef;
  refresh: () => void;
}) {
  const [detail, setDetail] = useState<AnalysisDetail>();
  const [error, setError] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const cancelAction = useCommandAction(hub);
  const submittingCancel = cancelAction.isRunning("cancel");
  const cancelPending = cancelAction.pendingConflict
    && hub.pending.some(p => p.idempotency_key === cancelAction.pendingConflict?.idempotency_key)
    ? cancelAction.pendingConflict
    : null;
  useEffect(() => {
    if (!open) return;
    let active = true;
    let timer: number;
    setError("");
    function query() {
      void hub.query<AnalysisDetail>(route, () => active).then(data => {
        setDetail(data);
        if (data.state === "running" || data.state === "queued" || (cancelling && data.task_state === "active")) {
          timer = window.setTimeout(query, 3000);
        }
      }, reason => {
        if (!sessionChanged(reason)) setError(codeOf(reason));
      });
    }
    query();
    return () => { active = false; window.clearTimeout(timer); };
  }, [open, route, revision, cancelling]);

  async function cancel(record: AnalysisDetail) {
    if (submittingCancel) return;
    const cancelLockKey = `task:${record.task_id}:cancel`;
    const result = await cancelAction.run(
      taskPath(record.task_id) + "/cancel",
      {
        expected_version: record.version, expected_control_revision: record.control_revision,
        cancel_reason: "用户取消部署分析",
      },
      "POST",
      { actionKey: "cancel", lockKey: cancelLockKey },
    );
    if (result.ok) {
      setCancelling(true);
      refresh();
    }
  }

  if (!detail) return error ? <ErrorNotice code={error} prefix="读取分析详情失败" /> : <span>正在查询分析进度…</span>;
  const { run, task_state, state } = detail;
  const cancelLockKey = `task:${detail.task_id}:cancel`;
  return (
    <>
      <div className="ch-btn-group" aria-live="polite">
        {task_state === "cancelled" ? <StatusBadge value="cancelled" label="分析已取消" /> : (
          <>
            <StatusBadge value={state} label={state === "succeeded" ? "分析成功" : undefined} />
            <span>任务 · {statusInfo(task_state).label}</span>
          </>
        )}
        <IdChip label="分析提交" value={detail.source_ref.revision} />
        {task_state === "active" && (
          <ActionButton
            type="button"
            size="sm"
            variant="danger"
            disabled={cancelling || submittingCancel || !hub.can("task.cancel", cancelLockKey)}
            disabledReason={hub.whyCannot("task.cancel", cancelLockKey)}
            onClick={() => void cancel(detail)}
          >
            {submittingCancel ? "提交取消…" : cancelling ? "等待停止确认" : "取消分析"}
          </ActionButton>
        )}
      </div>
      {cancelAction.error && (
        <ErrorNotice
          code={cancelAction.error}
          prefix="取消分析失败"
          action={cancelPending ? (
            <ActionButton
              size="sm"
              disabled={!hub.connectedLive || hub.isBusy(`retry:${cancelPending.idempotency_key}`)}
              disabledReason={hub.whyCannot(undefined, `retry:${cancelPending.idempotency_key}`)}
              onClick={() => {
                void hub.retry(cancelPending).then(res => {
                  if (res.ok) {
                    cancelAction.clearError();
                    setCancelling(true);
                    refresh();
                  } else if (res.error) {
                    cancelAction.setError(res.error);
                  }
                });
              }}
            >
              {hub.isBusy(`retry:${cancelPending.idempotency_key}`) ? "正在核对…" : "核对结果"}
            </ActionButton>
          ) : undefined}
        />
      )}
      {error && <ErrorNotice code={error} prefix="请刷新记录核对状态" />}
      {run.reason_code && state !== "succeeded" && task_state !== "cancelled"
        && <ErrorNotice code={run.reason_code} prefix="运行说明" tone="warn" />}
      <div><code>{detail.app_directory}</code> · {detail.reason}</div>
      <AnalysisCosts detail={detail} />
      {detail.handoff && (
        <DeploymentReview hub={hub} route={route + "/adoptions"} source={source} detail={detail}
          handoff={detail.handoff} refresh={refresh} />
      )}
    </>
  );
}

function AnalysisCosts({ detail }: { detail: AnalysisDetail }) {
  const { run, budget } = detail;
  return (
    <details className="ch-disclosure">
      <summary>模型请求与费用 · {run.request_count} 次 · 预算 {budget.amount} {budget.currency}<IconChevronDown size={14} /></summary>
      <div className="ch-disclosure-body ch-field">
        <div className="ch-btn-group">
          <IdChip label="分析" value={detail.analysis_id} />
          <IdChip label="任务" value={detail.task_id} />
          <IdChip label="运行" value={detail.run_id} />
          {detail.completion_report_id && <IdChip label="完成报告" value={detail.completion_report_id} />}
        </div>
        {!run.requests.length && <span className="ch-muted">暂无模型请求记录</span>}
        {run.requests.map(req => (
          <div className="ch-card-subtle ch-field" key={req.request_record_id}>
            <div className="ch-btn-group">
              <IdChip label="请求" value={req.request_record_id} />
              <StatusBadge value={req.state} />
              {req.service_tier && <span className="ch-code-tag">{serviceTierLabel(req.service_tier)}</span>}
            </div>
            <div>预留 {req.reserved_cost} {budget.currency} · 计算费用 {req.calculated_cost === null ? "待核对" : req.calculated_cost + " " + budget.currency}</div>
            <div>账单金额 {req.billed_amount === null ? "待核对" : req.billed_amount + " " + (req.billed_currency ?? "（币种待核对）")}</div>
            {req.reconciliation_evidence_ref && <div><IdChip label="核对依据" value={req.reconciliation_evidence_ref} /></div>}
          </div>
        ))}
        {run.truncated && <span className="ch-field-hint">这里只显示部分运行记录。</span>}
      </div>
    </details>
  );
}
