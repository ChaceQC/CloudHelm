import { useState } from "react";
import { objectPath } from "../api";
import type { AppNavigation } from "../lib/navigation";
import type { DeliverySummaryItem, RollbackPlanResult } from "../types";
import type { Hub } from "../useHub";
import { IconAlert, IconClose, IconPlan, IconRocket } from "./Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, KeyValueGrid, StatusBadge } from "./Primitives";

export function EnvironmentPlansTab({
  hub,
  projectId,
  envName,
  bindingId,
  currentEnvRevision,
  plans,
  nav,
  onDeployOther,
}: {
  hub: Hub;
  projectId: string;
  envName: string;
  bindingId: string;
  currentEnvRevision?: number;
  plans: DeliverySummaryItem[];
  nav: AppNavigation;
  onDeployOther: (bindingId: string) => void;
}) {
  const [rollingBackId, setRollingBackId] = useState("");
  const [error, setError] = useState("");
  const [plannedId, setPlannedId] = useState<string | null>(null);
  const [riskModal, setRiskModal] = useState<{ planItem: DeliverySummaryItem; result: RollbackPlanResult } | null>(null);
  const [riskAck, setRiskAck] = useState(false);

  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");

  const requestRollback = async (planItem: DeliverySummaryItem, acknowledgeMigrationRisk: boolean) => {
    setError("");
    setPlannedId(null);
    setRollingBackId(planItem.object_id);
    const body: Record<string, unknown> = {
      acknowledge_migration_risk: acknowledgeMigrationRisk,
    };
    if (planItem.operation_id) body.target_deployment_id = planItem.operation_id;
    if (planItem.release_id) body.target_release_id = planItem.release_id;
    if (planItem.config_revision_id) body.config_revision_id = planItem.config_revision_id;

    const route = `${objectPath(projectId, "environments", bindingId)}/rollbacks`;
    const outcome = await hub.command(route, body);
    setRollingBackId("");

    const rollback = outcome.receipt?.result as unknown as RollbackPlanResult | undefined;
    if (rollback && typeof rollback.outcome === "string") {
      if (rollback.outcome === "planned" && rollback.plan_id) {
        setRiskModal(null);
        setRiskAck(false);
        setPlannedId(rollback.plan_id);
        void hub.refreshInbox();
        return;
      }
      if (rollback.outcome === "migration_risk_confirmation_required") {
        setRiskAck(false);
        setRiskModal({ planItem, result: rollback });
        return;
      }
      setRiskModal(null);
      setError(rollback.code || "生成回滚计划未通过");
      return;
    }

    setRiskModal(null);
    if (outcome.error) setError(outcome.error);
  };

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head">
        <span className="ch-muted" style={{ fontSize: 12 }}>
          共 {plans.length} 条针对「{envName}」的部署计划
        </span>
        <div className="ch-btn-group">
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => onDeployOther(bindingId)}>
            <IconRocket size={12} />
            <span>新建部署计划</span>
          </button>
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openToolbox("plans")}>
            全部环境计划
          </button>
        </div>
      </div>

      {plannedId && (
        <Callout
          tone="success"
          title="已生成回滚部署计划"
          action={
            <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => nav.openPlan(plannedId)}>
              打开并批准计划
            </button>
          }
        >
          回滚计划 <IdChip value={plannedId} onClick={() => nav.openPlan(plannedId)} /> 已创建，请核对预检结果并批准后执行。
        </Callout>
      )}

      {error && <ErrorNotice code={error} prefix="生成回滚计划失败" />}

      {plans.length === 0 ? (
        <EmptyState
          icon={<IconPlan size={18} />}
          title="这个环境还没有部署计划"
          description="任务完成打包后会自动生成计划，也可以点「新建部署计划」手动创建。"
        />
      ) : (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>计划 ID</th>
                <th>状态</th>
                <th>目标 Release</th>
                <th>环境修订</th>
                <th>操作 ID</th>
                <th style={{ textAlign: "right" }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {plans.map(planItem => {
                const isSucceeded = planItem.status === "succeeded";
                const isCurrent = currentEnvRevision != null && planItem.revision === currentEnvRevision;
                const canRollbackRow = isSucceeded && Boolean(planItem.operation_id || planItem.release_id);
                const rollbackDisabledReason = !canManage
                  ? manageDisabledReason
                  : isCurrent
                    ? "当前环境正运行此修订版本"
                    : undefined;

                return (
                  <tr key={planItem.object_id}>
                    <td><IdChip value={planItem.object_id} onClick={() => nav.openPlan(planItem.object_id)} /></td>
                    <td>
                      <StatusBadge value={planItem.status ?? (planItem.approved ? "approved" : "approval_pending")} />
                    </td>
                    <td>
                      {planItem.release_id
                        ? <IdChip value={planItem.release_id} onClick={() => nav.openObject(planItem.release_id!)} />
                        : <span className="ch-muted">—</span>}
                    </td>
                    <td className="ch-mono">
                      r{planItem.revision}
                      {isCurrent && isSucceeded && <span className="ch-code-tag" style={{ marginLeft: 6 }}>当前</span>}
                    </td>
                    <td>
                      {planItem.operation_id
                        ? (
                          <IdChip
                            value={planItem.operation_id}
                            onClick={() => nav.openOperation({ kind: "deployment", operationId: planItem.operation_id!, autoQuery: true })}
                          />
                        )
                        : <span className="ch-muted">—</span>}
                    </td>
                    <td style={{ textAlign: "right" }}>
                      <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
                        {canRollbackRow && (
                          <ActionButton
                            size="sm"
                            disabled={!!rollbackDisabledReason || rollingBackId !== ""}
                            disabledReason={rollbackDisabledReason}
                            onClick={() => void requestRollback(planItem, false)}
                          >
                            {rollingBackId === planItem.object_id ? "生成中…" : "回滚到此版本"}
                          </ActionButton>
                        )}
                        <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(planItem.object_id)}>
                          打开详情
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {riskModal && (
        <div
          className="ch-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="确认数据库迁移风险"
          onClick={e => { if (e.target === e.currentTarget && !rollingBackId) setRiskModal(null); }}
        >
          <div className="ch-modal ch-modal-sm">
            <div className="ch-modal-head">
              <h2 className="ch-modal-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ color: "var(--warn-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
                <span>数据库迁移版本差异确认</span>
              </h2>
              <button
                type="button"
                className="ch-btn ch-btn-ghost ch-btn-icon"
                disabled={rollingBackId !== ""}
                aria-label="关闭"
                onClick={() => setRiskModal(null)}
              >
                <IconClose size={15} />
              </button>
            </div>
            <div className="ch-modal-body ch-form-stack">
              <Callout tone="warn" title="检测到数据库迁移版本变化">
                {riskModal.result.risk_summary || "当前数据库迁移版本与回滚目标版本不一致，请先确认旧版代码是否兼容当前数据库结构，或配合备份还原操作。"}
              </Callout>
              <KeyValueGrid items={[
                { label: "目标 Release", value: riskModal.result.target_release_id ?? riskModal.planItem.release_id ?? "—" },
                { label: "当前数据库版本", value: riskModal.result.current_database_revision ?? "无数据库" },
                { label: "目标数据库版本", value: riskModal.result.target_database_revision ?? "无数据库" },
              ]} />
              <label className="ch-check" style={{ fontSize: 13 }}>
                <input
                  type="checkbox"
                  checked={riskAck}
                  disabled={rollingBackId !== ""}
                  onChange={e => setRiskAck(e.target.checked)}
                />
                <span>我已核对数据库迁移版本差异与兼容性风险，确认生成此回滚计划。</span>
              </label>
            </div>
            <div className="ch-modal-foot">
              <button type="button" className="ch-btn" disabled={rollingBackId !== ""} onClick={() => setRiskModal(null)}>
                取消
              </button>
              <button
                type="button"
                className="ch-btn ch-btn-danger"
                disabled={!riskAck || rollingBackId !== ""}
                onClick={() => void requestRollback(riskModal.planItem, true)}
              >
                {rollingBackId !== "" ? "提交中…" : "确认风险并生成回滚计划"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
