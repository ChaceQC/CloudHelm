import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import { formatUtcTime } from "../lib/format";
import type { Deployment, DeploymentReadiness } from "../types";
import type { Hub } from "../useHub";
import { ActionButton, Callout, ErrorNotice, StatusBadge, TimeText } from "./Primitives";

const CHECK_LABELS = {
  https: "HTTPS 服务", archive: "制品归档", resources: "资源配额",
  configuration: "运行配置", callback: "节点回连", plan: "计划与环境",
};

function ReadinessResults({ result }: { result: DeploymentReadiness }) {
  return (
    <>
      <div className="ch-section-head">
        <StatusBadge value={result.ready ? "passed" : "blocked"} label={result.ready ? "预检通过" : "预检未通过"} />
        <TimeText value={result.checked_at} />
      </div>
      <div className="ch-table-wrap">
        <table className="ch-table">
          <thead><tr><th>检查项</th><th>结果</th><th>详情</th></tr></thead>
          <tbody>
            {result.checks.map((item, index) => (
              <tr key={index}>
                <td>{CHECK_LABELS[item.kind]} {item.role}</td>
                <td><StatusBadge value={item.passed ? "passed" : "failed"} label={item.passed ? "通过" : "未通过"} /></td>
                <td style={{ whiteSpace: "normal", overflowWrap: "anywhere" }}>
                  {item.detail} {!item.passed && <span className="ch-code-tag">{item.code}</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function PlanApproval({ hub, deployment }: { hub: Hub; deployment: Deployment }) {
  const { plan } = deployment;
  const route = objectPath(plan.value.project_id, "deployment-plans", plan.object_id);
  const deadlineMs = Date.parse(plan.value.start_before);
  const [confirmed, setConfirmed] = useState(false);
  const [nowMs, setNowMs] = useState(Date.now);
  const [expires, setExpires] = useState(() => new Date(Math.min(deadlineMs, nowMs + 15 * 60000)).toISOString());
  const [checking, setChecking] = useState(false);
  const [readiness, setReadiness] = useState<DeploymentReadiness | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    const timer = setInterval(() => setNowMs(Date.now()), 15000);
    return () => clearInterval(timer);
  }, []);

  const expiryMs = Date.parse(expires);
  const timeError = !Number.isFinite(expiryMs) || !/(Z|[+-]\d\d:\d\d)$/.test(expires) ? "请输入带时区的 ISO 8601 时间"
    : deadlineMs <= nowMs ? "计划已过期，请重新创建计划"
      : expiryMs <= nowMs ? "批准有效期必须晚于当前时间"
        : expiryMs > deadlineMs ? "批准有效期不得晚于计划执行截止时间" : undefined;
  const changed = deployment.environment_revision !== plan.value.expected_state.environment_revision
    || deployment.observed_state_digest !== plan.value.expected_state_digest;
  const checkDisabled = hub.whyCannot("deployment.approve") ?? (checking ? "正在预检" : undefined);
  const disabledReason = checkDisabled ?? timeError
    ?? (changed ? "环境状态与计划起点不同，请刷新并核对是否需要重新生成计划"
      : !readiness?.ready ? "批准前请先通过部署预检" : !confirmed ? "请确认已核对计划" : undefined);

  const check = async () => {
    setError("");
    setConfirmed(false);
    setReadiness(null);
    setChecking(true);
    try {
      const result = await hub.query<DeploymentReadiness>(`${route}/readiness`);
      if (result.plan_id !== plan.object_id || result.plan_digest !== plan.digest) {
        setError("预检结果与计划不符，请刷新部署计划");
      } else setReadiness(result);
    } catch (reason) {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    } finally {
      setChecking(false);
    }
  };

  const approve = async (event: React.FormEvent) => {
    event.preventDefault();
    if (disabledReason) return;
    setError("");
    const outcome = await hub.command(`${route}/approvals`, {
      plan_digest: plan.digest, expires_at: new Date(expires).toISOString(),
    });
    setConfirmed(false);
    setReadiness(null);
    if (outcome.error) setError(outcome.error);
  };

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">批准前预检</h3>
        <ActionButton type="button" disabled={!!checkDisabled} disabledReason={checkDisabled} onClick={check}>
          {checking ? "正在核对…" : readiness ? "重新预检" : "执行部署预检"}
        </ActionButton>
      </div>
      {readiness ? <ReadinessResults result={readiness} /> : (
        <span className="ch-muted">核对 HTTPS、各份归档、资源、配置、节点回连和计划。预检只读取状态。</span>
      )}
      {error && <ErrorNotice code={error} />}
      <form className="ch-card" onSubmit={approve}>
        <div className="ch-field">
          <div className="ch-field-label">
            <label htmlFor="deployment-approval-expires">批准有效期</label>
            <div className="ch-preset-row">
              {[15, 30, 60].map(minutes => (
                <button key={minutes} type="button" className="ch-preset-btn"
                  onClick={() => setExpires(new Date(Math.min(deadlineMs, Date.now() + minutes * 60000)).toISOString())}>
                  +{minutes} 分钟
                </button>
              ))}
              <button type="button" className="ch-preset-btn" onClick={() => setExpires(plan.value.start_before)}>
                至执行截止
              </button>
            </div>
          </div>
          <input id="deployment-approval-expires" className="ch-input ch-input-mono" value={expires}
            onChange={e => setExpires(e.target.value)} required spellCheck={false} />
          {timeError ? <span className="ch-valid-pill bad">{timeError}</span> : (
            <div className="ch-field-hint">
              <TimeText value={expires} mode="countdown" /> · {formatUtcTime(expires)}
            </div>
          )}
        </div>

        {hub.identity && <div>审批人当前会话到期时间 <TimeText value={hub.identity.expires_at} mode="countdown" /></div>}
        {!timeError && hub.identity && Date.parse(hub.identity.expires_at) < expiryMs && (
          <Callout tone="warn">当前会话会先于批准有效期到期，届时后续步骤将无法取得许可。</Callout>
        )}
        {!timeError && expiryMs - nowMs < plan.value.max_runtime_seconds * 1000 && (
          <Callout tone="warn">
            批准剩余时间短于各步骤的时限总和（{plan.value.max_runtime_seconds} 秒）。网络较慢时，请为后续步骤留出时间。
          </Callout>
        )}

        <span className="ch-muted">批准后立即入队，节点会自动领取。每步开始前都要核对计划、批准有效期和原审批人的会话。</span>
        <label className="ch-check">
          <input type="checkbox" checked={confirmed} disabled={!readiness?.ready} onChange={e => setConfirmed(e.target.checked)} />
          <span>{plan.value.recovery_of
            ? "我已核对原操作、恢复版本、预检结果和计划摘要，确认保留数据库修订并接受所列服务的中断影响。"
            : "我已核对预检结果、计划摘要、来源提交、目标环境、配置差异、数据库迁移和停止策略。"}</span>
        </label>
        <div className="ch-section-head">
          <span className="ch-muted">{disabledReason}</span>
          <ActionButton type="submit" variant="primary" disabled={!!disabledReason} disabledReason={disabledReason}>
            {plan.value.recovery_of ? "批准恢复并入队" : "批准并入队"}
          </ActionButton>
        </div>
      </form>
    </section>
  );
}
