import type { BudgetCurrency } from "../types";

export interface PolicySelection {
  acceptance: "" | "handbook-v1" | "handbook-v2" | "node-pair-v1" | "node-pair-v2" | "reference-notes";
  human_test: "" | "required" | "disabled";
}

export function DevelopmentPolicies({ value, onChange }: {
  value: PolicySelection;
  onChange: (value: PolicySelection) => void;
}) {
  return (
    <div className="ch-field">
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">独立验收包</span>
          <select className="ch-select ch-select-sm" value={value.acceptance}
            onChange={e => onChange({ ...value, acceptance: e.target.value as PolicySelection["acceptance"] })}>
            <option value="">请选择与项目对应的包</option>
            <option value="handbook-v1">观星手册 v1</option>
            <option value="handbook-v2">观星手册 v2</option>
            <option value="node-pair-v1">Node 双服务 v1</option>
            <option value="node-pair-v2">Node 双服务 v2</option>
            <option value="reference-notes">便签应用（含服务改名版）</option>
          </select>
        </label>
        <label className="ch-field">
          <span className="ch-field-label">人工测试</span>
          <select className="ch-select ch-select-sm" value={value.human_test}
            onChange={e => onChange({ ...value, human_test: e.target.value as PolicySelection["human_test"] })}>
            <option value="">请选择测试要求</option>
            <option value="required">通过后才能完成</option>
            <option value="disabled">无需人工测试</option>
          </select>
        </label>
      </div>
      <span className="ch-field-hint">使用项目开发资源策略（project-development）。没有对应验收包时，仍可分析部署要求。</span>
    </div>
  );
}

export interface DeploymentBudget {
  amount: string;
  currency: BudgetCurrency;
}

export const validAmount = (amount: string) => /^(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?$/.test(amount);

export function BudgetFields({ label, value, onChange }: {
  label: string;
  value: DeploymentBudget;
  onChange: (value: DeploymentBudget) => void;
}) {
  return (
    <div className="ch-form-row">
      <label className="ch-field">
        <span className="ch-field-label">{label}</span>
        <input className="ch-input ch-input-sm ch-input-mono" inputMode="decimal" maxLength={25}
          placeholder="请填写金额" value={value.amount}
          onChange={e => onChange({ ...value, amount: e.target.value.trim() })} />
        {value.amount && !validAmount(value.amount) && <span className="ch-field-hint">请填非负金额，最多 16 位整数和 8 位小数。</span>}
      </label>
      <label className="ch-field">
        <span className="ch-field-label">币种</span>
        <select className="ch-select ch-select-sm" value={value.currency}
          onChange={e => onChange({ ...value, currency: e.target.value as BudgetCurrency })}>
          <option value="USD">USD · 美元</option>
          <option value="CNY">CNY · 人民币</option>
        </select>
      </label>
    </div>
  );
}
