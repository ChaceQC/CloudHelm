import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import { formatLocalTime } from "../lib/format";
import { approvalExpiry, useHubTime } from "../lib/hubTime";
import type { Deployment, DeploymentReadiness } from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown } from "./Icons";
import { ActionButton, Callout, ErrorNotice, StatusBadge, TimeText } from "./Primitives";

const CHECK_LABELS = {
  https: "HTTPS 服务", archive: "制品归档", resources: "资源配额",
  configuration: "运行配置", callback: "节点回连", plan: "计划与环境",
};

type ExpiryPreset = "auto" | "15" | "30" | "60" | "deadline" | "custom";

function ReadinessResults({ result }: { result: DeploymentReadiness }) {
  return (
    <>
      <div className="ch-section-head">
        <StatusBadge value={result.ready ? "passed" : "blocked"} label={result.ready ? "预检全部通过" : "预检未通过"} />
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
  const cachedReadiness = deployment.latest_readiness?.plan_digest === plan.digest
    ? deployment.latest_readiness
    : null;

  const [confirmed, setConfirmed] = useState(false);
  const nowMs = useHubTime(15_000);
  const [preset, setPreset] = useState<ExpiryPreset>("auto");
  const [customExpires, setCustomExpires] = useState(() => approvalExpiry(deadlineMs, 30, nowMs));
  const [checking, setChecking] = useState(false);
  const [readiness, setReadiness] = useState<DeploymentReadiness | null>(cachedReadiness);
  const [error, setError] = useState("");

  useEffect(() => {
    if (cachedReadiness && !readiness) setReadiness(cachedReadiness);
  }, [cachedReadiness]);

  const resolveExpiry = (at: number) => {
    if (preset === "auto") return null;
    if (preset === "deadline") return plan.value.start_before;
    if (preset === "custom") return customExpires;
    return approvalExpiry(deadlineMs, Number(preset), at);
  };

  const resolvedExpiresIso = resolveExpiry(nowMs);
  const expiryMs = resolvedExpiresIso ? Date.parse(resolvedExpiresIso) : Math.min(deadlineMs, nowMs + 30 * 60_000);
  const timeError = deadlineMs <= nowMs
    ? "计划已过期，请重新生成计划"
    : preset === "custom" && (!Number.isFinite(expiryMs) || !/(Z|[+-]\d\d:\d\d)$/.test(customExpires))
      ? "请输入有效的 ISO 8601 时间（带时区）"
      : expiryMs <= nowMs
        ? "批准有效期必须晚于当前时间"
        : expiryMs > deadlineMs
          ? "批准有效期不能晚于计划截止时间"
          : undefined;

  const changed = deployment.environment_revision !== plan.value.expected_state.environment_revision
    || deployment.observed_state_digest !== plan.value.expected_state_digest;
  const checkDisabled = hub.whyCannot("deployment.approve") ?? (checking ? "正在预检" : undefined);
  const disabledReason = checkDisabled ?? timeError
    ?? (changed ? "环境状态已变化，请重新生成部署计划"
      : !readiness?.ready ? "请先确认部署预检全部通过" : !confirmed ? "请勾选确认已核对计划" : undefined);

  const check = async () => {
    setError("");
    setConfirmed(false);
    setChecking(true);
    try {
      const result = await hub.query<DeploymentReadiness>(`${route}/readiness`);
      if (result.plan_id !== plan.object_id || result.plan_digest !== plan.digest) {
        setError("预检结果与当前计划不符，请刷新页面");
      } else {
        setReadiness(result);
      }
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
    const body: Record<string, unknown> = { plan_digest: plan.digest };
    const expiresAt = resolveExpiry(hub.now());
    if (expiresAt) {
      body.expires_at = new Date(expiresAt).toISOString();
    }
    const outcome = await hub.command(`${route}/approvals`, body);
    setConfirmed(false);
    if (outcome.ok) void hub.refreshInbox();
    else if (outcome.error) setError(outcome.error);
  };

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">部署前预检（L3）</h3>
        <ActionButton type="button" size="sm" disabled={!!checkDisabled} disabledReason={checkDisabled} onClick={check}>
          {checking ? "正在核对…" : readiness ? "重新预检" : "执行预检"}
        </ActionButton>
      </div>
      {readiness ? <ReadinessResults result={readiness} /> : (
        <span className="ch-muted">检查 HTTPS、制品归档、资源配额、运行配置和节点回连，不会修改线上服务。</span>
      )}
      {error && <ErrorNotice code={error} />}

      <form className="ch-card" onSubmit={approve}>
        <div className="ch-field">
          <span className="ch-field-label">批准有效期</span>
          <div className="ch-preset-row">
            {([
              ["auto", "默认（30 分钟内自动计算）"],
              ["15", "15 分钟"],
              ["30", "30 分钟"],
              ["60", "60 分钟"],
              ["deadline", "至计划截止"],
            ] as const).map(([key, label]) => (
              <button
                key={key}
                type="button"
                className={`ch-preset-btn ${preset === key ? "active" : ""}`}
                onClick={() => setPreset(key)}
              >
                {label}
              </button>
            ))}
          </div>
          {timeError ? (
            <span className="ch-valid-pill bad">{timeError}</span>
          ) : (
            <span className="ch-field-hint">
              {preset === "auto"
                ? "由服务端自动取 30 分钟、计划截止时间和当前登录有效期三者中的较早值。"
                : `预计有效至本地时间 ${formatLocalTime(resolvedExpiresIso!)}`}
            </span>
          )}
        </div>

        <details className="ch-disclosure">
          <summary><span>自定义截止时间（高级）</span><IconChevronDown size={13} /></summary>
          <div className="ch-disclosure-body ch-field">
            <input
              id="deployment-approval-expires"
              className="ch-input ch-input-mono"
              value={customExpires}
              onChange={e => { setCustomExpires(e.target.value); setPreset("custom"); }}
              spellCheck={false}
            />
          </div>
        </details>

        {!timeError && hub.identity && preset !== "auto" && Date.parse(hub.identity.expires_at) < expiryMs && (
          <Callout tone="warn">当前登录会话会早于所选有效期过期，届时后续步骤将无法取得许可。</Callout>
        )}

        <label className="ch-check">
          <input type="checkbox" checked={confirmed} disabled={!readiness?.ready} onChange={e => setConfirmed(e.target.checked)} />
          <span>{plan.value.step_inputs.health_verify.database_revision === null
            ? "我已核对预检结果、目标环境、站点入口端口和 HTTP 探针，确认本次部署不涉及数据库迁移。"
            : plan.value.recovery_of
              ? "我已核对原操作、恢复版本和预检结果，确认保留数据库修订并接受服务短暂中断。"
              : "我已核对预检结果、改动摘要、目标环境、服务影响和数据库迁移计划。"}</span>
        </label>

        <div className="ch-section-head">
          <span className="ch-muted">{disabledReason ?? "批准后立即下发给目标节点执行。"}</span>
          <ActionButton type="submit" variant="primary" disabled={!!disabledReason} disabledReason={disabledReason}>
            {plan.value.recovery_of ? "批准恢复并开始执行" : "批准部署"}
          </ActionButton>
        </div>
      </form>
    </section>
  );
}
