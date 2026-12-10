import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "./api";
import { IconCheck, IconCopy, IconPlan } from "./components/Icons";
import { PlanBaselineSection, PlanSpecSection, PlanStepperSection } from "./components/PlanReviewSections";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { formatLocalTime, formatUtcTime } from "./lib/format";
import type { AppNavigation } from "./lib/navigation";
import { FAILURE_POLICY_LABELS } from "./lib/status";
import type { Deployment, DeploymentPreflight, Json } from "./types";
import type { Hub } from "./useHub";

export function PlanPanel({ hub, planId, nav }: { hub: Hub; planId: string; nav: AppNavigation }) {
  const [value, setValue] = useState<Deployment | null>(null);
  const [confirmed, setConfirmed] = useState(false);
  const [error, setError] = useState("");
  const [expires, setExpires] = useState("");
  const [copiedDigest, setCopiedDigest] = useState(false);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [preflighting, setPreflighting] = useState(false);
  const [preflightResult, setPreflightResult] = useState<DeploymentPreflight | null>(null);
  const [preflightError, setPreflightError] = useState("");
  const [closeoutDigest, setCloseoutDigest] = useState("");
  const [closingOut, setClosingOut] = useState(false);
  const [closeoutError, setCloseoutError] = useState("");
  const projectId = hub.snapshot?.project.project_id ?? "";
  const cursor = hub.snapshot?.cursor;
  const captured = hub.snapshot?.captured_at;

  useEffect(() => {
    const id = setInterval(() => setNowMs(Date.now()), 15000);
    return () => clearInterval(id);
  }, []);

  useEffect(() => {
    let active = true;
    setValue(null); setConfirmed(false); setError("");
    setPreflightResult(null); setPreflightError(""); setCloseoutError("");
    if (!planId || !projectId) return;
    void hub.query<Deployment>(objectPath(projectId, "deployment-plans", planId)).then(next => {
      if (!active) return;
      setValue(next);
      const deadline = Date.parse(String(next.plan.value.start_before));
      setExpires(new Date(Math.min(deadline, Date.now() + 15 * 60000)).toISOString());
    }).catch(reason => { if (active && !sessionChanged(reason)) setError(codeOf(reason)); });
    return () => { active = false; };
  }, [planId, projectId, cursor, captured]);

  useEffect(() => {
    if (!copiedDigest) return;
    const t = setTimeout(() => setCopiedDigest(false), 1400);
    return () => clearTimeout(t);
  }, [copiedDigest]);

  if (!planId) {
    return (
      <div className="ch-detail-pane">
        <EmptyState icon={<IconPlan size={20} />} title="选择部署计划" description="在左侧选择一条固定部署计划以审阅基线、服务、步骤并执行批准。" />
      </div>
    );
  }
  if (error) {
    return (
      <div className="ch-detail-pane">
        <div className="ch-detail-scroll"><ErrorNotice code={error} prefix="读取固定部署计划失败" /></div>
      </div>
    );
  }
  if (!value) {
    return (
      <div className="ch-detail-pane">
        <EmptyState icon={<IconPlan size={20} />} title="正在读取固定计划…" />
      </div>
    );
  }

  const plan = value.plan.value;
  const binding = (plan.binding as Json) ?? {};
  const configuration = (plan.configuration as Json) ?? {};
  const config = (configuration.configuration as Json) ?? {};
  const expectedState = (plan.expected_state as Json) ?? {};
  const normalizedSpec = (plan.normalized_spec as Json) ?? {};
  const steps = (plan.steps as Array<{
    step_id: string; kind: string; max_runtime_seconds: number; stop_mode: string;
    on_failure?: string; result_query_ref: string; input_ref: string; input_digest: string;
    preconditions_digest: string; postconditions_digest: string; compensation_step_id?: string | null;
  }>) ?? [];
  const stepInputs = (plan.step_inputs as Record<string, Json>) ?? {};
  const hasDbMigration = steps.some(s => s.kind === "database_migrate");

  const deadlineMs = Date.parse(String(plan.start_before));
  const expiryMs = Date.parse(expires);
  const validTime = Number.isFinite(expiryMs) && expiryMs > nowMs && expiryMs <= deadlineMs;
  const timeValidationMsg = !Number.isFinite(expiryMs)
    ? "时间格式无效（需带时区的 ISO 8601 字符串）"
    : expiryMs <= nowMs
      ? "批准有效期必须晚于当前时间"
      : expiryMs > deadlineMs
        ? "批准有效期不得晚于计划执行截止时间"
        : "有效期校验通过";

  const applyPreset = (minutes: number | "deadline") => {
    const target = minutes === "deadline"
      ? deadlineMs
      : Math.min(deadlineMs, Date.now() + minutes * 60000);
    if (Number.isFinite(target)) setExpires(new Date(target).toISOString());
  };

  const approveDisabledReason = hub.whyCannot("deployment.approve")
    ?? (!validTime ? timeValidationMsg : !confirmed ? "请先勾选下方核对确认项" : undefined);

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header no-tabs">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>部署计划 · {String(binding.target_id ?? "未指定目标")}</span>
              <StatusBadge value={value.status} />
            </h2>
            <div className="ch-detail-subtitle">
              <IdChip value={value.plan.object_id} label="Plan" />
              <IdChip
                value={String(plan.release_id ?? "")}
                label="Release"
                onClick={plan.release_id ? () => nav.openObject(String(plan.release_id)) : undefined}
                jumpTitle="跳转到交付对象查看此 Release"
              />
              <IdChip
                value={String(config.config_revision_id ?? "")}
                label="配置"
                onClick={config.config_revision_id ? () => nav.openObject(String(config.config_revision_id)) : undefined}
                jumpTitle="跳转到交付对象查看此配置修订"
              />
              {value.operation_id && (
                <IdChip
                  value={value.operation_id}
                  label="原 Op"
                  onClick={() => nav.openOperation({
                    kind: "deployment",
                    operationId: value.plan.object_id,
                    autoQuery: true,
                  })}
                  jumpTitle="前往原操作查询核对部署状态"
                />
              )}
            </div>
          </div>
        </div>
      </div>

      <div className="ch-detail-scroll">
        {/* Full Fixed Digest Audit Bar */}
        <div className="ch-digest-bar">
          <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0 }}>
            <span style={{ fontSize: 11, fontWeight: 600, color: "var(--accent)" }}>
              固定计划摘要（批准将严格绑定此摘要）
            </span>
            <span className="ch-digest-code">{value.plan.digest}</span>
          </div>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            onClick={() => {
              void navigator.clipboard?.writeText(value.plan.digest).then(() => setCopiedDigest(true)).catch(() => {});
            }}
          >
            {copiedDigest ? <IconCheck size={12} /> : <IconCopy size={12} />}
            <span>{copiedDigest ? "已复制" : "复制完整摘要"}</span>
          </button>
        </div>

        {/* High-level Deployment Guardrails */}
        <KeyValueGrid
          items={[
            { label: "目标环境", value: <IdChip value={String(binding.environment_id ?? "")} /> },
            { label: "执行截止 (start_before)", value: <TimeText value={String(plan.start_before ?? "")} mode="countdown" /> },
            { label: "最大运行窗口", value: <span className="ch-mono">{String(plan.max_runtime_seconds ?? "—")} 秒</span> },
            { label: "健康观察窗口", value: <span className="ch-mono">{String(plan.health_window_seconds ?? 30)} 秒</span> },
            { label: "失联处理策略", value: FAILURE_POLICY_LABELS[String(plan.on_disconnect ?? "wait_and_reconcile")] ?? String(plan.on_disconnect ?? "—") },
            { label: "失败处理策略", value: FAILURE_POLICY_LABELS[String(plan.compensation ?? "stop_and_reconcile")] ?? String(plan.compensation ?? "—") },
          ]}
        />

        {/* Structured Review Sections */}
        <PlanBaselineSection
          expectedState={expectedState}
          currentEnvRevision={value.environment_revision}
          hasDbMigration={hasDbMigration}
        />

        <PlanSpecSection normalizedSpec={normalizedSpec} configuration={configuration} />

        <PlanStepperSection steps={steps} stepInputs={stepInputs} />

        {/* Approval Decision Card */}
        <section className="ch-section">
          <div className="ch-section-head">
            <h3 className="ch-section-title">部署批准决策</h3>
          </div>

          {!value.approval ? (
            <form
              className="ch-card"
              onSubmit={e => {
                e.preventDefault();
                if (!confirmed || !validTime) return;
                void hub.command(`${objectPath(projectId, "deployment-plans", value.plan.object_id)}/approvals`, {
                  plan_digest: value.plan.digest,
                  expires_at: new Date(expires).toISOString(),
                });
              }}
            >
              <div className="ch-field">
                <div className="ch-field-label">
                  <span>批准有效期（不晚于执行截止）</span>
                  <div className="ch-preset-row">
                    <button type="button" className="ch-preset-btn" onClick={() => applyPreset(15)}>+15 分钟</button>
                    <button type="button" className="ch-preset-btn" onClick={() => applyPreset(30)}>+30 分钟</button>
                    <button type="button" className="ch-preset-btn" onClick={() => applyPreset("deadline")}>至执行截止</button>
                  </div>
                </div>
                <input
                  className="ch-input ch-input-mono"
                  value={expires}
                  onChange={e => setExpires(e.target.value)}
                  required
                  spellCheck={false}
                />
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                  <span className={`ch-valid-pill ${validTime ? "ok" : "bad"}`}>
                    {validTime && <IconCheck size={12} />}
                    <span>{timeValidationMsg}</span>
                  </span>
                  {Number.isFinite(expiryMs) && (
                    <span className="ch-field-hint ch-mono">
                      本地：{formatLocalTime(expires)} · UTC：{formatUtcTime(expires)}
                    </span>
                  )}
                </div>
              </div>

              <label className="ch-check">
                <input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />
                <span>我已核对本计划完整摘要、目标环境、服务配置、数据库迁移影响与停止核对策略</span>
              </label>

              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                <span className="ch-muted">批准仅记录授权许可依据，不代表远端部署已开始或已完成。</span>
                <ActionButton
                  type="submit"
                  variant="primary"
                  disabled={!hub.can("deployment.approve") || !confirmed || !validTime}
                  disabledReason={approveDisabledReason}
                >
                  批准此计划
                </ActionButton>
              </div>
            </form>
          ) : (
            <Callout tone="success" title="计划已批准 · 批准记录不代表已经执行，当前状态以上方业务事实为准">
              <div style={{ marginTop: 8, display: "flex", flexDirection: "column", gap: 10 }}>
                <KeyValueGrid
                  items={[
                    { label: "批准记录 ID", value: <IdChip value={String(value.approval.approval_id ?? "")} /> },
                    { label: "批准人", value: <IdChip value={String(value.approval.approver_user_id ?? "")} /> },
                    { label: "批准时间", value: <TimeText value={String(value.approval.approved_at ?? "")} /> },
                    { label: "批准有效期", value: <TimeText value={String(value.approval.expires_at ?? "")} mode="countdown" /> },
                    {
                      label: "绑定 Operation",
                      value: (
                        <IdChip
                          value={String(value.approval.operation_id ?? "")}
                          onClick={() => nav.openOperation({
                            kind: "deployment",
                            operationId: value.plan.object_id,
                            autoQuery: true,
                          })}
                          jumpTitle="前往原操作查询核对部署执行事实"
                        />
                      ),
                    },
                  ]}
                />
                <JsonDrawer value={value.approval} title="查看完整批准记录 JSON" />
              </div>
            </Callout>
          )}
        </section>

        {value.approval && (
          <section className="ch-section">
            <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
              <h3 className="ch-section-title">部署预检与异常收尾</h3>
              <ActionButton
                size="sm"
                disabled={preflighting || !hub.generation}
                onClick={() => {
                  setPreflighting(true);
                  setPreflightError("");
                  setPreflightResult(null);
                  void hub.postRead<DeploymentPreflight>(
                    `${objectPath(projectId, "deployment-plans", value.plan.object_id)}/preflight`,
                    { plan_digest: value.plan.digest },
                  ).then(
                    res => { setPreflightResult(res); setPreflighting(false); },
                    reason => {
                      setPreflighting(false);
                      if (!sessionChanged(reason)) setPreflightError(codeOf(reason));
                    },
                  );
                }}
              >
                {preflighting ? "正在执行预检…" : "执行部署预检 (Preflight)"}
              </ActionButton>
            </div>

            {preflightResult && (
              <Callout tone="success" title="部署预检通过 (ready_for_remote_handoff)">
                检测时间：<TimeText value={preflightResult.checked_at} />；关联操作 <IdChip value={preflightResult.operation_id} />。
                预检为只读核验（`grants_start_permission: false`），实际启动仍由远端节点在线拉取并逐步获取许可。
              </Callout>
            )}
            {preflightError && <ErrorNotice code={preflightError} prefix="部署预检未通过" />}

            {["needs_reconciliation", "closeout_pending", "execution_registered"].includes(value.status) && (
              <form
                className="ch-card"
                onSubmit={async e => {
                  e.preventDefault();
                  if (!closeoutDigest.trim()) return;
                  setCloseoutError("");
                  setClosingOut(true);
                  const outcome = await hub.command(
                    `${objectPath(projectId, "deployment-plans", value.plan.object_id)}/closeout`,
                    {
                      plan_digest: value.plan.digest,
                      receipt_digest: closeoutDigest.trim(),
                    },
                  );
                  setClosingOut(false);
                  if (outcome.ok) setCloseoutDigest("");
                  else if (outcome.error) setCloseoutError(outcome.error);
                }}
              >
                <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                  <strong style={{ fontSize: 13 }}>提交异常部署受控收尾 (Closeout)</strong>
                  <span className="ch-muted">
                    适用于归档阶段超时或失联中断后的收尾确认（含非首次安装保留原服务基线），核验远端收尾回执摘要并释放环境操作锁。
                  </span>
                </div>
                <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                  <input
                    className="ch-input ch-input-mono"
                    value={closeoutDigest}
                    onChange={e => setCloseoutDigest(e.target.value)}
                    placeholder="远端回执摘要 sha256:..."
                    required
                  />
                  <ActionButton
                    type="submit"
                    size="sm"
                    variant="danger"
                    disabled={closingOut || !hub.can("operation.reconcile") || !closeoutDigest.trim()}
                    disabledReason={hub.whyCannot("operation.reconcile")}
                  >
                    {closingOut ? "正在收尾…" : "提交受控收尾"}
                  </ActionButton>
                </div>
                {closeoutError && <ErrorNotice code={closeoutError} prefix="提交异常收尾失败" />}
              </form>
            )}
          </section>
        )}

        <section className="ch-section">
          <JsonDrawer value={value} title="查看完整计划与执行原始事实 JSON" />
        </section>
      </div>
    </article>
  );
}
