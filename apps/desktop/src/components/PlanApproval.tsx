import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import { formatLocalTime, shortenId } from "../lib/format";
import { approvalExpiry, useHubTime } from "../lib/hubTime";
import { useCommandAction } from "../lib/useCommandAction";
import "../styles/deploy.css";
import type { Deployment, DeploymentReadiness } from "../types";
import type { Hub } from "../useHub";
import { IconCheckCircle, IconRefresh, IconShieldAlert } from "./Icons";
import { ActionButton, Callout, ErrorNotice, StatusBadge, TimeText } from "./Primitives";

const CHECK_LABELS: Record<DeploymentReadiness["checks"][number]["kind"], string> = {
  https: "HTTPS 服务",
  archive: "制品归档",
  resources: "资源配额",
  configuration: "运行配置",
  callback: "节点回连",
  plan: "计划与环境",
};

type ExpiryPreset = "auto" | "15" | "30" | "60" | "deadline";

function ReadinessResults({ result }: { result: DeploymentReadiness }) {
  return (
    <>
      <div className="ch-section-head">
        <StatusBadge
          value={result.ready ? "passed" : "blocked"}
          label={result.ready ? "预检全部通过" : "预检未通过"}
          domain="deployment"
        />
        <TimeText value={result.checked_at} />
      </div>
      <div className="ch-table-wrap">
        <table className="ch-table">
          <thead>
            <tr>
              <th>检查项</th>
              <th>结果</th>
              <th>详情</th>
            </tr>
          </thead>
          <tbody>
            {result.checks.map((item, index) => (
              <tr key={`${item.kind}-${item.role ?? index}`}>
                <td>
                  {CHECK_LABELS[item.kind] ?? item.kind}
                  {item.role ? ` (${item.role})` : ""}
                </td>
                <td>
                  <StatusBadge
                    value={item.passed ? "passed" : "failed"}
                    label={item.passed ? "通过" : "未通过"}
                    domain="deployment"
                  />
                </td>
                <td style={{ whiteSpace: "normal", overflowWrap: "anywhere" }}>
                  {item.detail}{" "}
                  {!item.passed && <span className="ch-code-tag">{item.code}</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}

export function PlanApproval({
  hub,
  deployment,
  onReadinessChange,
  onApproved,
  onOpenModal,
}: {
  hub: Hub;
  deployment: Deployment;
  onReadinessChange?: (readiness: DeploymentReadiness | null) => void;
  onApproved?: () => void;
  onOpenModal?: () => void;
}) {
  const { plan } = deployment;
  const planValue = plan.value;
  const route = objectPath(planValue.project_id, "deployment-plans", plan.object_id);
  const deadlineMs = Date.parse(planValue.start_before);
  const cachedReadiness = deployment.latest_readiness?.plan_digest === plan.digest
    ? deployment.latest_readiness
    : null;

  const [confirmed, setConfirmed] = useState(false);
  const nowMs = useHubTime(15_000);
  const [preset, setPreset] = useState<ExpiryPreset>("auto");
  const [checking, setChecking] = useState(false);
  const [readiness, setReadiness] = useState<DeploymentReadiness | null>(cachedReadiness);
  const [checkError, setCheckError] = useState("");
  const approveAction = useCommandAction(hub);

  const lockKey = `plan:${plan.object_id}:approve`;
  const submitting = approveAction.isRunning("approve") || hub.isBusy(lockKey);

  useEffect(() => {
    if (cachedReadiness && !readiness) {
      setReadiness(cachedReadiness);
      onReadinessChange?.(cachedReadiness);
    }
  }, [cachedReadiness]);

  const resolveExpiry = (at: number): string | null => {
    if (preset === "auto") return null;
    if (preset === "deadline") return planValue.start_before;
    return approvalExpiry(deadlineMs, Number(preset), at);
  };

  const resolvedExpiresIso = resolveExpiry(nowMs);
  const expiryMs = resolvedExpiresIso
    ? Date.parse(resolvedExpiresIso)
    : Number.isFinite(deadlineMs) ? Math.min(deadlineMs, nowMs + 30 * 60_000) : NaN;

  const timeError = deadlineMs <= nowMs
    ? "计划已过期，请重新生成计划"
    : expiryMs <= nowMs
      ? "有效期已过，请重新选择"
      : expiryMs > deadlineMs
        ? "有效期不能晚于计划截止时间"
        : undefined;

  const stateChanged = deployment.environment_revision !== planValue.expected_state.environment_revision
    || deployment.observed_state_digest !== planValue.expected_state_digest;
  const permDisabled = hub.whyCannot("deployment.approve", lockKey);
  const checkDisabled = permDisabled ?? (checking ? "正在预检" : undefined);
  const disabledReason = permDisabled
    ?? timeError
    ?? (stateChanged ? "环境状态已变化，请重新生成计划" : undefined)
    ?? (!readiness?.ready ? "请先确认部署前预检全部通过" : undefined)
    ?? (!confirmed ? "请勾选确认后再批准" : undefined);

  const runReadiness = async () => {
    if (checking) return;
    setCheckError("");
    setConfirmed(false);
    setChecking(true);
    try {
      const result = await hub.query<DeploymentReadiness>(`${route}/readiness`);
      if (result.plan_id !== plan.object_id || result.plan_digest !== plan.digest) {
        setCheckError("预检结果与当前计划不一致，请刷新页面重试");
      } else {
        setReadiness(result);
        onReadinessChange?.(result);
      }
    } catch (reason) {
      if (!sessionChanged(reason)) setCheckError(codeOf(reason));
    } finally {
      setChecking(false);
    }
  };

  const handleApprove = async (event: React.FormEvent) => {
    event.preventDefault();
    if (disabledReason || submitting) return;
    const body: Record<string, unknown> = { plan_digest: plan.digest };
    const expiresAt = resolveExpiry(hub.now());
    if (expiresAt) {
      body.expires_at = new Date(expiresAt).toISOString();
    }
    const outcome = await approveAction.run(`${route}/approvals`, body, "POST", {
      actionKey: "approve",
      lockKey,
    });
    setConfirmed(false);
    if (outcome.ok) {
      void hub.refreshInbox();
      onApproved?.();
    }
  };

  const servicesOrder = planValue.step_inputs?.service_update?.order ?? [];
  const downtimeServices = planValue.step_inputs?.service_update?.downtime_services ?? [];
  const hasMigrationStep = Boolean(
    planValue.steps?.some(step => step.kind === "database_migrate"),
  );
  const targetDbRev = planValue.step_inputs?.health_verify?.database_revision ?? null;
  const isRecovery = Boolean(planValue.recovery_of);
  const isAppRollback = Boolean(planValue.rollback_skip_migrations || planValue.rollback_source_deployment_id);
  const involvesMigration = !isRecovery && !isAppRollback && hasMigrationStep;

  return (
    <section className="ch-approval-top">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <h3 className="ch-section-title">预检与批准</h3>
          <span className="ch-muted" style={{ fontSize: 12 }}>
            截止 <TimeText value={planValue.start_before} mode="countdown" />
          </span>
        </div>
        <div className="ch-btn-group">
          <ActionButton
            type="button"
            size="sm"
            disabled={!!checkDisabled}
            disabledReason={checkDisabled}
            onClick={() => void runReadiness()}
          >
            <IconRefresh size={12} />
            <span>{checking ? "预检中…" : readiness ? "重新预检" : "执行预检"}</span>
          </ActionButton>
          {onOpenModal && (
            <ActionButton
              type="button"
              size="sm"
              disabled={!!permDisabled}
              disabledReason={permDisabled}
              onClick={onOpenModal}
            >
              <span>弹窗核对</span>
            </ActionButton>
          )}
        </div>
      </div>

      {servicesOrder.length > 0 && (
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 12 }}>
          <span className="ch-muted">影响服务：</span>
          {servicesOrder.map(svc => {
            const hasDowntime = downtimeServices.includes(svc);
            return (
              <span
                key={svc}
                className="ch-code-inline"
                title={hasDowntime ? "该服务更新期间会短暂中断" : undefined}
              >
                {svc}{hasDowntime ? "（短暂中断）" : ""}
              </span>
            );
          })}
        </div>
      )}

      {involvesMigration ? (
        <Callout tone="danger" title="本次部署包含数据库迁移">
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <IconShieldAlert size={13} />
            <span>
              {targetDbRev
                ? `目标数据库修订：${shortenId(targetDbRev, 16, 6)}。迁移执行后不能自动回退数据结构，建议先确认已有数据备份。`
                : "部署流程包含数据库迁移步骤，请确认已做好数据备份。"}
            </span>
          </div>
        </Callout>
      ) : isAppRollback ? (
        <Callout tone="warn" title="应用版本回滚（不改动业务数据库）">
          <div>
            仅回滚应用容器，不动业务数据库，保留当前数据库版本
            {targetDbRev ? `（${shortenId(targetDbRev, 16, 6)}）` : ""}。
          </div>
          {planValue.rollback_risk_summary && (
            <div style={{ marginTop: 4 }}>{planValue.rollback_risk_summary}</div>
          )}
          <div className="ch-muted" style={{ marginTop: 4, fontSize: 12 }}>
            如需还原业务数据，请前往环境的「数据备份」执行恢复。
          </div>
        </Callout>
      ) : isRecovery ? (
        <Callout tone="warn" title="恢复计划将保留当前数据库版本">
          本次仅恢复服务版本并跳过数据库迁移，受影响服务会短暂中断。
        </Callout>
      ) : (
        <Callout tone="info" title="本次部署不涉及数据库迁移">
          仅更新应用服务和运行配置。
        </Callout>
      )}

      {checkError && <ErrorNotice code={checkError} prefix="预检失败" />}
      {readiness ? (
        <ReadinessResults result={readiness} />
      ) : (
        <p className="ch-muted" style={{ margin: 0, fontSize: 12 }}>
          还没有预检结果，请先点击「执行预检」核对制品、配额、配置和节点状态。
        </p>
      )}

      <form className="ch-form-stack" onSubmit={e => void handleApprove(e)}>
        <div className="ch-field">
          <span className="ch-field-label">批准有效期</span>
          <div className="ch-preset-row">
            {([
              ["auto", "默认（30 分钟内）"],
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
                ? "有效期将在 30 分钟内自动计算。"
                : `预计有效至 ${formatLocalTime(resolvedExpiresIso!)}`}
            </span>
          )}
        </div>

        {!timeError && hub.identity && preset !== "auto" && Date.parse(hub.identity.expires_at) < expiryMs && (
          <Callout tone="warn">当前登录会话会早于所选有效期过期，届时未执行的步骤将停止。</Callout>
        )}

        {stateChanged && (
          <Callout tone="warn">环境状态在计划生成后发生了变化，需要重新生成部署计划。</Callout>
        )}

        <label className="ch-check">
          <input
            type="checkbox"
            checked={confirmed}
            disabled={!readiness?.ready || submitting}
            onChange={e => setConfirmed(e.target.checked)}
          />
          <span>
            {involvesMigration
              ? "我已核对预检结果、影响服务和数据库迁移风险，确认批准部署。"
              : isAppRollback
                ? "我已核对回滚版本、预检结果与风险说明，确认仅回滚应用容器并保留当前数据库版本。"
                : isRecovery
                  ? "我已核对恢复版本和预检结果，确认保留数据库版本并执行恢复。"
                  : "我已核对目标环境、影响服务和预检结果，确认批准部署。"}
          </span>
        </label>

        {approveAction.error && <ErrorNotice code={approveAction.error} prefix="批准部署失败" />}

        <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
          <span className="ch-muted" style={{ fontSize: 12 }}>
            {disabledReason ?? "批准后立即下发给目标节点执行。"}
          </span>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={!!disabledReason || submitting}
            disabledReason={disabledReason}
          >
            <IconCheckCircle size={13} />
            <span>
              {submitting
                ? "提交中…"
                : isRecovery
                  ? "确认批准并恢复"
                  : isAppRollback
                    ? "确认批准并开始回滚"
                    : "确认批准并开始部署"}
            </span>
          </ActionButton>
        </div>
      </form>
    </section>
  );
}
