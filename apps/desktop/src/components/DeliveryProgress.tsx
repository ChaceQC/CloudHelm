import type { AppNavigation } from "../lib/navigation";
import { explainCode } from "../lib/status";
import type { DeliveryDeployment, DeliverySummaryItem, ProjectDeliveryPolicy } from "../types";
import { IdChip, StatusBadge } from "./Primitives";

const STEP_NAMES = {
  task: "开发", agent_run: "Agent 执行", autopilot: "自动流程", merge: "合入", git_push: "推送合入提交",
  final_check: "正式验收", release_check: "发布验证", release: "发布版本",
  deployment_plan: "部署计划", deployment: "部署", monitoring: "上线观察",
};

const INPUT_NAMES = {
  parameter: "参数", secret_env: "密钥变量", secret_file: "机密文件", config_file: "配置文件",
};

const STATE_LABELS: Record<string, string> = {
  created: "已生成",
  planned: "已生成",
  approval_pending: "待审批",
  config_needed: "待补配置",
  rejected: "计划未通过",
  waiting_external: "等待结果",
  waiting_user: "等待处理",
  pending_first_sample: "等待首轮样本",
  passed: "观察通过",
  failed: "观察未通过",
  gap: "监测缺口",
};

const MONITORING_LABELS: Record<NonNullable<DeliveryDeployment["monitoring_status"]>, string> = {
  disabled: "未启用监测",
  pending_first_sample: "上线观察 · 等待首轮样本",
  passed: "上线观察通过",
  failed: "上线观察失败",
  gap: "上线观察 · 监测缺口",
};

interface StepDetails {
  reason_code: string | null;
  resume_by: string | null;
}

interface DeliveryStep extends StepDetails {
  kind: keyof typeof STEP_NAMES;
  state: string;
}

export interface DeliveryProgressView {
  delivery_id: string;
  policy: ProjectDeliveryPolicy;
  merge_state: string | null;
  configuration: {
    commit: string;
    compose_path: string;
    inputs: {
      name: string;
      services: string[];
      kind: keyof typeof INPUT_NAMES;
      target: string;
      required: boolean;
      parameter_type: string | null;
      mode: string | null;
    }[];
  } | null;
  release_id: string | null;
  binding_ids: string[];
  deployments: DeliveryDeployment[];
  last_completed: DeliveryStep | null;
  current: DeliveryStep | null;
  final_result: DeliveryStep | null;
}

function StepDetails({ reason_code: code, resume_by: next }: StepDetails) {
  const reason = code && explainCode(code).title;
  return (
    <>
      {reason && reason !== code && code !== "deployment_manual_approval_required" && <span>{reason}</span>}
      {next && <span title={code ?? undefined}>下一步 · {next}</span>}
      {code && !next && reason === code && <span className="ch-code-tag">{code}</span>}
    </>
  );
}

export function DeliveryProgress({ delivery, objects, nav }: {
  delivery: DeliveryProgressView;
  objects: DeliverySummaryItem[];
  nav: AppNavigation;
}) {
  const { last_completed: last, current, final_result: result, release_id: releaseId } = delivery;
  const step = current ?? result;
  const config = delivery.configuration;
  const environments = new Map(objects.filter(o => o.kind === "environment").map(o => [o.object_id, o.environment_id]));
  const targets = new Map(delivery.deployments.map(target => [target.binding_id, target]));

  return (
    <section className="ch-card" aria-label="交付进度">
      <div className="ch-section-head">
        <div className="ch-btn-group">
          <h3 className="ch-section-title">交付进度</h3>
          <IdChip value={delivery.delivery_id} />
        </div>
        {last && last.kind !== result?.kind && <span className="ch-muted">最近完成 · {STEP_NAMES[last.kind]}</span>}
      </div>
      {step && step.kind !== "deployment" && step.kind !== "deployment_plan" && (
        <div className="ch-btn-group">
          <strong>{current ? "当前" : "结果"} · {STEP_NAMES[step.kind]}</strong>
          <StatusBadge value={step.state} label={STATE_LABELS[step.state]} />
          <StepDetails {...step} />
          {result?.kind === "task" && result.state === "completed" && <span>如需发布，请手动发起。</span>}
          {result?.kind === "release" && <span>本次未选择部署环境。</span>}
        </div>
      )}
      {config && config.inputs.length > 0 && (
        <details>
          <summary>
            {delivery.merge_state === "merged" ? "合入版本" : "集成候选"} · 运行配置 {config.inputs.length} 项
            {" · "}<code title={config.commit}>{config.commit.slice(0, 12)}</code>
          </summary>
          <div className="ch-table-wrap">
            <table className="ch-table" aria-label="运行配置清单">
              <caption>{config.compose_path}</caption>
              <thead><tr><th>服务</th><th>配置项</th><th>类型</th><th>读取位置</th><th>上线时</th></tr></thead>
              <tbody>
                {config.inputs.map(input => (
                  <tr key={input.kind + ":" + input.name}>
                    <td>{input.services.join("、")}</td>
                    <td><code>{input.name}</code></td>
                    <td>{INPUT_NAMES[input.kind]} {input.parameter_type ?? input.mode}</td>
                    <td><code>{input.target.replace(/^environment\./, "")}</code></td>
                    <td>{input.required ? "必填" : input.kind === "parameter" ? "有默认值" : "可选"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      )}
      {delivery.binding_ids.map((id, index) => {
        const target = targets.get(id);
        const planId = target?.plan_id;
        const state = target?.state;
        const monStatus = target?.monitoring_status ?? null;
        const monReason = target?.monitoring_reason ? explainCode(target.monitoring_reason) : null;
        const requiredProbes = target?.required_probes ?? 0;
        const passedProbes = target?.passed_probes ?? 0;
        return (
          <div key={id} style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div className="ch-btn-group" style={{ flexWrap: "wrap" }}>
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDeploy(id)}>
                {index + 1}. {environments.get(id) || id}
              </button>
              {state
                ? <StatusBadge value={state} domain="deployment" label={STATE_LABELS[state]} />
                : <span className="ch-muted">{releaseId ? "尚未生成计划" : "尚未发布"}</span>}
              {monStatus && monStatus !== "disabled" && (
                <StatusBadge
                  value={monStatus}
                  label={
                    requiredProbes > 0
                      ? `${MONITORING_LABELS[monStatus]}（${passedProbes}/${requiredProbes} 探针）`
                      : MONITORING_LABELS[monStatus]
                  }
                />
              )}
              {target && <StepDetails {...target} />}
              {planId && (
                <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(planId)}>查看计划</button>
              )}
            </div>
            {monStatus && monStatus !== "disabled" && monStatus !== "passed" && monReason && (
              <div className="ch-muted" style={{ fontSize: 12, paddingLeft: 4 }} title={target?.monitoring_reason ?? undefined}>
                监测说明：{monReason.title}{monReason.hint ? `（${monReason.hint}）` : ""}
              </div>
            )}
          </div>
        );
      })}
    </section>
  );
}
