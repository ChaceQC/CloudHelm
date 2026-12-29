import { useEffect, useRef } from "react";
import { formatLocalTime } from "../../lib/format";
import { apiProtocolShortLabel } from "../../lib/modelOptions";
import type {
  BudgetCurrency,
  ModelConfigCatalogView,
  ModelConfigView,
  RepositoryView,
  SourceRevisionView,
} from "../../types";
import { validAmount } from "../DeploymentFields";
import { IconCheck, IconChevronDown, IconFolder, IconSliders, IconSparkles } from "../Icons";
import { repositoryLabel } from "../ProjectDeliveryFields";

export type EmptyStagePopoverKind = "source" | "model" | "budget" | null;

const BUDGET_PRESETS = ["5", "10", "20", "50"] as const;

export function shortBranchName(ref?: string | null): string {
  return ref?.replace(/^refs\/heads\//, "") || "未登记";
}

export interface EmptyStageChipBarProps {
  openPopover: EmptyStagePopoverKind;
  onTogglePopover: (kind: EmptyStagePopoverKind) => void;
  repos: readonly RepositoryView[];
  selectedRepo?: RepositoryView;
  revisions: readonly SourceRevisionView[];
  selectedRevision?: SourceRevisionView;
  followLatest: boolean;
  onSelectRepo: (repoId: string) => void;
  onSelectRevision: (revisionId: string) => void;
  onToggleFollowLatest: (next: boolean) => void;
  modelCatalog?: ModelConfigCatalogView | null;
  canSetProjectDefaultModel: boolean;
  settingDefaultModelId: string | null;
  onSetProjectDefaultModel: (configId: string) => void;
  budgetAmount: string;
  budgetCurrency: BudgetCurrency;
  modelCurrency: BudgetCurrency | null;
  onChangeBudgetAmount: (amount: string) => void;
  onChangeBudgetCurrency: (currency: BudgetCurrency) => void;
  advancedOpen: boolean;
  onToggleAdvanced: () => void;
}

export function EmptyStageChipBar({
  openPopover,
  onTogglePopover,
  repos,
  selectedRepo,
  revisions,
  selectedRevision,
  followLatest,
  onSelectRepo,
  onSelectRevision,
  onToggleFollowLatest,
  modelCatalog,
  canSetProjectDefaultModel,
  settingDefaultModelId,
  onSetProjectDefaultModel,
  budgetAmount,
  budgetCurrency,
  modelCurrency,
  onChangeBudgetAmount,
  onChangeBudgetCurrency,
  advancedOpen,
  onToggleAdvanced,
}: EmptyStageChipBarProps) {
  const barRef = useRef<HTMLDivElement | null>(null);
  const sourceBtnRef = useRef<HTMLButtonElement | null>(null);
  const modelBtnRef = useRef<HTMLButtonElement | null>(null);
  const budgetBtnRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (!openPopover) return;
    const onMouseDown = (e: MouseEvent) => {
      if (barRef.current && !barRef.current.contains(e.target as Node)) {
        onTogglePopover(null);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        const trigger = openPopover === "source"
          ? sourceBtnRef.current
          : openPopover === "model"
            ? modelBtnRef.current
            : budgetBtnRef.current;
        onTogglePopover(null);
        trigger?.focus();
      }
    };
    document.addEventListener("mousedown", onMouseDown);
    window.addEventListener("keydown", onKeyDown, true);
    return () => {
      document.removeEventListener("mousedown", onMouseDown);
      window.removeEventListener("keydown", onKeyDown, true);
    };
  }, [openPopover, onTogglePopover]);

  const effectiveDefault = modelCatalog?.effective_default ?? null;
  const allConfigs: Array<{ cfg: ModelConfigView; scopeLabel: string }> = [
    ...(modelCatalog?.project_configs ?? []).filter(c => c.enabled).map(cfg => ({ cfg, scopeLabel: "项目" })),
    ...(modelCatalog?.global_configs ?? []).filter(c => c.enabled).map(cfg => ({ cfg, scopeLabel: "全局" })),
  ];
  const effectiveCfg = effectiveDefault
    ? allConfigs.find(item => item.cfg.config_id === effectiveDefault.config_id)?.cfg ?? null
    : null;

  const sourceChipText = selectedRepo
    ? `${repositoryLabel(selectedRepo)} · ${
        followLatest
          ? `${shortBranchName(selectedRepo.target_branch)} (最新)`
          : selectedRevision?.commit_sha.slice(0, 7) ?? shortBranchName(selectedRepo.target_branch)
      }`
    : "未接入代码仓库";

  const modelChipText = effectiveDefault
    ? `${effectiveDefault.model_name}${effectiveCfg ? ` · ${apiProtocolShortLabel(effectiveCfg.api_protocol)}` : ""}`
    : "未配置默认模型";

  const currencySymbol = budgetCurrency === "CNY" ? "¥" : "$";
  const budgetChipText = `${currencySymbol}${budgetAmount || "—"} ${budgetCurrency}`;

  return (
    <div ref={barRef} className="ch-empty-chips">
      {/* 代码来源 */}
      <div className="ch-popover-anchor">
        <button
          ref={sourceBtnRef}
          type="button"
          className="ch-composer-chip"
          aria-expanded={openPopover === "source"}
          onClick={() => onTogglePopover(openPopover === "source" ? null : "source")}
        >
          <IconFolder size={14} />
          <span className="ch-truncate" style={{ maxWidth: 230 }}>{sourceChipText}</span>
          <IconChevronDown size={14} />
        </button>

        {openPopover === "source" && (
          <div className="ch-conv-popover down" role="dialog" aria-label="选择代码来源" style={{ minWidth: 320 }}>
            <strong style={{ fontSize: "var(--text-xs)" }}>代码来源与基准提交</strong>
            {repos.length === 0 ? (
              <span className="ch-muted">该项目尚未登记代码仓库。</span>
            ) : (
              <>
                <label className="ch-field">
                  <span className="ch-field-label" style={{ fontSize: "var(--text-xs)" }}>代码仓库</span>
                  <select
                    className="ch-select ch-select-sm"
                    value={selectedRepo?.repository_id ?? ""}
                    onChange={e => onSelectRepo(e.target.value)}
                  >
                    {repos.map(repo => (
                      <option key={repo.repository_id} value={repo.repository_id}>
                        {shortBranchName(repo.target_branch)} · {repositoryLabel(repo)}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="ch-check" style={{ fontSize: "var(--text-xs)" }}>
                  <input
                    type="checkbox"
                    checked={followLatest}
                    onChange={e => onToggleFollowLatest(e.target.checked)}
                  />
                  <span>提交时跟随目标分支最新提交（follow_latest）</span>
                </label>

                {!followLatest && (
                  <label className="ch-field">
                    <span className="ch-field-label" style={{ fontSize: "var(--text-xs)" }}>基准源码版本</span>
                    <select
                      className="ch-select ch-select-sm ch-input-mono"
                      value={selectedRevision?.source_revision_id ?? ""}
                      disabled={revisions.length === 0}
                      onChange={e => onSelectRevision(e.target.value)}
                    >
                      {revisions.map(rev => (
                        <option key={rev.source_revision_id} value={rev.source_revision_id}>
                          {rev.commit_sha.slice(0, 7)}
                          {rev.commit_summary
                            ? ` · ${rev.commit_summary.subject}（${formatLocalTime(rev.commit_summary.authored_at)}）`
                            : ` · ${shortBranchName(rev.branch)}`}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </>
            )}
          </div>
        )}
      </div>

      {/* 生效默认模型 */}
      <div className="ch-popover-anchor">
        <button
          ref={modelBtnRef}
          type="button"
          className="ch-composer-chip"
          aria-expanded={openPopover === "model"}
          onClick={() => onTogglePopover(openPopover === "model" ? null : "model")}
        >
          <IconSparkles size={14} />
          <span className="ch-truncate" style={{ maxWidth: 200 }}>{modelChipText}</span>
          <IconChevronDown size={14} />
        </button>

        {openPopover === "model" && (
          <div className="ch-conv-popover down" role="dialog" aria-label="生效默认模型" style={{ minWidth: 320 }}>
            <strong style={{ fontSize: "var(--text-xs)" }}>项目生效默认模型</strong>
            {allConfigs.length === 0 ? (
              <span className="ch-muted">暂无可用模型配置，请前往设置页添加。</span>
            ) : (
              <div className="ch-model-option-list">
                {allConfigs.map(({ cfg, scopeLabel }) => {
                  const isCurrentDefault = effectiveDefault?.config_id === cfg.config_id;
                  const canAssignProject = canSetProjectDefaultModel && cfg.scope_kind === "project" && !isCurrentDefault;
                  const busy = settingDefaultModelId === cfg.config_id;
                  return (
                    <div
                      key={cfg.config_id}
                      className={`ch-model-option-row${isCurrentDefault ? " is-default" : ""}`}
                    >
                      <div className="ch-stack-xs ch-min-w-0">
                        <span className="ch-truncate" style={{ fontWeight: 500 }}>
                          {cfg.default_model_name}
                        </span>
                        <span className="ch-muted" style={{ fontSize: "var(--text-2xs, 11px)" }}>
                          [{scopeLabel}] {cfg.display_name} · {apiProtocolShortLabel(cfg.api_protocol)}
                        </span>
                      </div>
                      {isCurrentDefault ? (
                        <span className="ch-msg-badge info">
                          <IconCheck size={14} />
                          <span>当前生效</span>
                        </span>
                      ) : canAssignProject ? (
                        <button
                          type="button"
                          className="ch-btn ch-btn-xs"
                          disabled={Boolean(settingDefaultModelId)}
                          onClick={() => onSetProjectDefaultModel(cfg.config_id)}
                        >
                          {busy ? "设置中…" : "设为项目默认"}
                        </button>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            )}
            <span className="ch-field-hint">
              新任务按项目生效默认模型启动；进入会话后可在底部栏按消息临时切换模型或推理强度。
            </span>
          </div>
        )}
      </div>

      {/* 预算上限 */}
      <div className="ch-popover-anchor">
        <button
          ref={budgetBtnRef}
          type="button"
          className="ch-composer-chip"
          aria-expanded={openPopover === "budget"}
          onClick={() => onTogglePopover(openPopover === "budget" ? null : "budget")}
        >
          <span className="ch-tabular">{budgetChipText}</span>
          <IconChevronDown size={14} />
        </button>

        {openPopover === "budget" && (
          <div className="ch-conv-popover down" role="dialog" aria-label="设置预算上限" style={{ minWidth: 280 }}>
            <strong style={{ fontSize: "var(--text-xs)" }}>任务预算上限</strong>
            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label" style={{ fontSize: "var(--text-xs)" }}>金额</span>
                <input
                  className="ch-input ch-input-sm ch-input-mono"
                  inputMode="decimal"
                  maxLength={25}
                  value={budgetAmount}
                  onChange={e => onChangeBudgetAmount(e.target.value.trim())}
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label" style={{ fontSize: "var(--text-xs)" }}>币种</span>
                <select
                  className="ch-select ch-select-sm"
                  value={budgetCurrency}
                  onChange={e => onChangeBudgetCurrency(e.target.value as BudgetCurrency)}
                >
                  <option value="USD">USD</option>
                  <option value="CNY">CNY</option>
                </select>
              </label>
            </div>
            {budgetAmount && !validAmount(budgetAmount) && (
              <span className="ch-field-hint" style={{ color: "var(--danger-fg)" }}>
                请填写有效的非负十进制金额。
              </span>
            )}
            <div className="ch-preset-row">
              {BUDGET_PRESETS.map(val => (
                <button
                  key={val}
                  type="button"
                  className={`ch-preset-btn${budgetAmount === val ? " active" : ""}`}
                  onClick={() => onChangeBudgetAmount(val)}
                >
                  {currencySymbol}{val}
                </button>
              ))}
            </div>
            {modelCurrency && modelCurrency !== budgetCurrency && (
              <span className="ch-field-hint">
                当前生效模型按 {modelCurrency} 计价，建议与模型币种保持一致。
              </span>
            )}
          </div>
        )}
      </div>

      {/* 高级选项开关 */}
      <button
        type="button"
        className={`ch-composer-chip${advancedOpen ? " is-modified" : ""}`}
        aria-expanded={advancedOpen}
        onClick={onToggleAdvanced}
      >
        <IconSliders size={14} />
        <span>高级选项</span>
        <IconChevronDown size={14} />
      </button>
    </div>
  );
}
