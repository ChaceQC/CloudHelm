import { describeProjectAcceptance, describeProjectPreview } from "../lib/preview";
import type { BudgetCurrency, ProjectAcceptanceConfig, ProjectAutomationInput, ProjectAutomationSettings, ProjectPreviewConfig } from "../types";

export interface PolicySelection {
  human_test: "" | "required" | "disabled";
  skip_allowed?: boolean;
}

export function DevelopmentPolicies({ settings, value, onChange, preview, acceptance, followLatest }: {
  settings: ProjectAutomationInput | ProjectAutomationSettings | undefined;
  value: PolicySelection;
  onChange: (value: PolicySelection) => void;
  preview?: ProjectPreviewConfig | null;
  acceptance?: ProjectAcceptanceConfig | null;
  followLatest?: boolean;
}) {
  const previewHint = describeProjectPreview(preview);
  const humanTestRequired = settings?.default_human_test === "required";
  const skipForbidden = humanTestRequired && !settings?.default_human_test_skip_allowed;
  const acceptanceSummary = settings?.delivery_policy?.acceptance === "required" && acceptance?.mode === "none"
    ? "项目要求至少一项验收检查。请确认所选提交的 cloudhelm.project.json 中已声明检查项。"
    : describeProjectAcceptance(acceptance);
  const commandCount = acceptance?.commands?.length ?? 0;
  const httpCount = acceptance?.http_checks?.length ?? 0;

  return (
    <div className="ch-field">
      <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 12 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          <strong>自动验收配置</strong>
          <span className="ch-code-tag">
            {!acceptance ? "待读取"
              : acceptance.mode === "none" ? "未配置"
                : acceptance.mode === "commands" ? `命令检查 · ${commandCount} 条`
                  : `HTTP 检查 · ${httpCount} 项`}
          </span>
          {acceptance?.mode === "http_checks" && commandCount > 0 && (
            <span className="ch-code-tag">附带命令 · {commandCount} 条</span>
          )}
        </div>
        <span className="ch-muted">{followLatest ? "提交需求时读取目标分支最新提交的验收配置。" : acceptanceSummary}</span>
      </div>
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">人工测试策略</span>
          <select
            className="ch-select ch-select-sm"
            value={value.human_test}
            onChange={e => {
              const human_test = e.target.value as PolicySelection["human_test"];
              onChange({
                ...value,
                human_test,
                skip_allowed: human_test === "required" ? !!value.skip_allowed : false,
              });
            }}
          >
            {value.human_test === "" && <option value="">请选择测试要求</option>}
            <option value="disabled" disabled={humanTestRequired}>无需人工测试</option>
            <option value="required">完成任务前需要人工测试</option>
          </select>
        </label>
      </div>
      {value.human_test === "required" && (
        <label className="ch-check" style={{ fontSize: 12 }}>
          <input
            type="checkbox"
            disabled={skipForbidden}
            checked={!!value.skip_allowed}
            onChange={e => onChange({ ...value, skip_allowed: e.target.checked })}
          />
          <span>{skipForbidden ? "项目要求完成人工测试，不允许跳过" : "允许测试人员填写原因后跳过人工测试"}</span>
        </label>
      )}
      {previewHint && <span className="ch-field-hint">{previewHint}</span>}
      {!followLatest && <span className="ch-field-hint">以上预览来自所选提交的 cloudhelm.project.json。</span>}
    </div>
  );
}

export interface DeploymentBudget {
  amount: string;
  currency: BudgetCurrency;
}

export const validAmount = (amount: string) => /^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$/.test(amount);

export function BudgetFields({
  label,
  value,
  onChange,
  currencyHint,
}: {
  label: string;
  value: DeploymentBudget;
  onChange: (value: DeploymentBudget) => void;
  currencyHint?: string;
}) {
  return (
    <div className="ch-field">
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">{label}</span>
          <input
            className="ch-input ch-input-sm ch-input-mono"
            inputMode="decimal"
            maxLength={25}
            placeholder="请填写金额"
            value={value.amount}
            onChange={e => onChange({ ...value, amount: e.target.value.trim() })}
          />
          {value.amount && !validAmount(value.amount) && (
            <span className="ch-field-hint">请填非负金额，最多 16 位整数和 8 位小数。</span>
          )}
        </label>
        <label className="ch-field">
          <span className="ch-field-label">币种</span>
          <select
            className="ch-select ch-select-sm"
            value={value.currency}
            onChange={e => onChange({ ...value, currency: e.target.value as BudgetCurrency })}
          >
            <option value="USD">USD · 美元</option>
            <option value="CNY">CNY · 人民币</option>
          </select>
        </label>
      </div>
      {currencyHint && <span className="ch-field-hint">{currencyHint}</span>}
    </div>
  );
}
