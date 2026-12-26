import { useMemo, useState } from "react";
import { objectPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { useCommandAction } from "../lib/useCommandAction";
import "../styles/deploy.css";
import type { DeliverySummaryItem, ReleaseListItem, RollbackPlanResult, Task } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconPlan, IconRocket } from "./Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

function describeRelease(
  releaseId: string | null | undefined,
  releaseMap: Map<string, ReleaseListItem>,
  taskTitleMap: Map<string, string>,
  fallbackTitle?: string | null,
): { heading: string; shortCommit: string; createdAt?: string } | null {
  if (!releaseId) return null;
  const rel = releaseMap.get(releaseId);
  const seq = rel?.sequence_number != null ? `#${rel.sequence_number}` : "";
  const taskId = typeof rel?.value.task_id === "string" ? rel.value.task_id : "";
  const shortCommit = typeof rel?.value.source_commit === "string" ? rel.value.source_commit.slice(0, 8) : "";
  const srcRev = rel?.source_revision_id ?? (typeof rel?.value.source_revision_id === "string" ? rel.value.source_revision_id : "");
  const fallback = !taskId
    ? (shortCommit ? `源码提交 ${shortCommit}` : srcRev ? `源码 ${shortenId(srcRev, 10)}` : shortenId(releaseId, 12, 6))
    : shortenId(releaseId, 12, 6);
  const title = rel?.task_title
    || fallbackTitle
    || (taskId ? taskTitleMap.get(taskId) : undefined)
    || fallback;
  return {
    heading: seq ? `${seq} ${title}` : title,
    shortCommit,
    createdAt: rel?.created_at,
  };
}

export function EnvironmentPlansTab({
  hub,
  projectId,
  envName,
  bindingId,
  currentEnvRevision,
  plans,
  releaseItems = [],
  nav,
  onDeployOther,
}: {
  hub: Hub;
  projectId: string;
  envName: string;
  bindingId: string;
  currentEnvRevision?: number;
  plans: DeliverySummaryItem[];
  releaseItems?: ReleaseListItem[];
  nav: AppNavigation;
  onDeployOther: (bindingId: string) => void;
}) {
  const [rollingBackId, setRollingBackId] = useState("");
  const [plannedId, setPlannedId] = useState<string | null>(null);
  const [rollbackModal, setRollbackModal] = useState<{
    planItem: DeliverySummaryItem;
    risk: RollbackPlanResult | null;
  } | null>(null);
  const [riskAck, setRiskAck] = useState(false);

  const rollbackAction = useCommandAction(hub);
  const rollbackLockKey = `env:${bindingId}:rollback`;
  const isRollingBack = rollbackAction.isRunning(rollbackLockKey) || hub.isBusy(rollbackLockKey);

  const releaseMap = useMemo(
    () => new Map(releaseItems.map(item => [item.object_id, item])),
    [releaseItems],
  );
  const taskTitleMap = useMemo(
    () => new Map<string, string>((hub.tasks ?? []).map((t: Task) => [t.task_id, t.declaration.title])),
    [hub.tasks],
  );

  const canManage = hub.can("project.manage", rollbackLockKey);
  const manageDisabledReason = hub.whyCannot("project.manage", rollbackLockKey);
  const currentPlan = currentEnvRevision != null
    ? plans.find(p => p.revision === currentEnvRevision && p.status === "succeeded")
      ?? plans.find(p => p.revision === currentEnvRevision)
    : undefined;

  const requestRollback = async (planItem: DeliverySummaryItem, acknowledgeMigrationRisk: boolean) => {
    if (isRollingBack) return;
    setPlannedId(null);
    setRollingBackId(planItem.object_id);
    const body: Record<string, unknown> = {
      acknowledge_migration_risk: acknowledgeMigrationRisk,
    };
    if (planItem.operation_id) body.target_deployment_id = planItem.operation_id;
    if (planItem.release_id) body.target_release_id = planItem.release_id;
    if (planItem.config_revision_id) body.config_revision_id = planItem.config_revision_id;

    const route = `${objectPath(projectId, "environments", bindingId)}/rollbacks`;
    try {
      const outcome = await rollbackAction.run(route, body, "POST", {
        lockKey: rollbackLockKey,
        actionKey: rollbackLockKey,
      });
      const rollback = outcome.receipt?.result as unknown as RollbackPlanResult | undefined;
      if (rollback && typeof rollback.outcome === "string") {
        if (outcome.ok && rollback.outcome === "planned" && rollback.plan_id) {
          setRollbackModal(null);
          setRiskAck(false);
          setPlannedId(rollback.plan_id);
          void hub.refreshInbox();
          return;
        }
        if (rollback.outcome === "migration_risk_confirmation_required") {
          rollbackAction.clearError();
          setRiskAck(false);
          setRollbackModal({ planItem, risk: rollback });
          return;
        }
        rollbackAction.setError(rollback.code || "生成回滚计划未通过");
        return;
      }

      if (!outcome.ok && !outcome.error) {
        rollbackAction.setError("生成回滚计划未通过");
      }
    } finally {
      setRollingBackId("");
    }
  };

  const openRollbackConfirm = (planItem: DeliverySummaryItem) => {
    rollbackAction.clearError();
    setRiskAck(false);
    setRollbackModal({ planItem, risk: null });
  };

  const isRiskStage = Boolean(rollbackModal?.risk);
  const currentReleaseInfo = describeRelease(currentPlan?.release_id, releaseMap, taskTitleMap, currentPlan?.task_title);
  const rollbackTargetReleaseId = rollbackModal?.risk?.target_release_id ?? rollbackModal?.planItem.release_id ?? null;
  const targetReleaseInfo = describeRelease(
    rollbackTargetReleaseId,
    releaseMap,
    taskTitleMap,
    rollbackModal?.planItem.task_title,
  );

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

      {!rollbackModal && rollbackAction.error && <ErrorNotice code={rollbackAction.error} prefix="生成回滚计划失败" />}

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
                <th>目标版本</th>
                <th>状态</th>
                <th>环境修订</th>
                <th>计划 / 时间</th>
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
                const relInfo = describeRelease(planItem.release_id, releaseMap, taskTitleMap, planItem.task_title);

                return (
                  <tr key={planItem.object_id}>
                    <td>
                      {planItem.release_id && relInfo ? (
                        <button
                          type="button"
                          className="ch-release-btn"
                          title={`${relInfo.heading}${relInfo.shortCommit ? ` · ${relInfo.shortCommit}` : ""}\n${planItem.release_id}`}
                          onClick={() => nav.openRelease(planItem.release_id!)}
                        >
                          <span className="ch-release-main">{relInfo.heading}</span>
                          <span className="ch-release-sub">
                            {relInfo.shortCommit && <span className="ch-code-inline">{relInfo.shortCommit}</span>}
                            {(relInfo.createdAt || planItem.created_at) && (
                              <TimeText value={relInfo.createdAt ?? planItem.created_at} relativeOnly />
                            )}
                          </span>
                        </button>
                      ) : (
                        <span className="ch-muted">—</span>
                      )}
                    </td>
                    <td>
                      <StatusBadge
                        value={planItem.status ?? (planItem.approved ? "approved" : "approval_pending")}
                        domain="deployment"
                      />
                    </td>
                    <td className="ch-mono">
                      r{planItem.revision}
                      {isCurrent && isSucceeded && <span className="ch-code-tag" style={{ marginLeft: 6 }}>当前</span>}
                    </td>
                    <td>
                      <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                        <IdChip value={planItem.object_id} onClick={() => nav.openPlan(planItem.object_id)} />
                        {planItem.created_at && (
                          <span className="ch-muted" style={{ fontSize: 12 }}>
                            <TimeText value={planItem.created_at} relativeOnly />
                          </span>
                        )}
                      </div>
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
                            disabled={!!rollbackDisabledReason || isRollingBack}
                            disabledReason={rollbackDisabledReason}
                            onClick={() => openRollbackConfirm(planItem)}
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

      <ConfirmDialog
        open={rollbackModal !== null}
        size="md"
        danger
        busy={isRollingBack}
        title={isRiskStage ? "确认数据库迁移风险并回滚？" : "确认生成回滚部署计划？"}
        confirmLabel={isRiskStage ? "确认风险并生成回滚计划" : "确认生成回滚计划"}
        confirmDisabled={isRiskStage && !riskAck}
        confirmDisabledReason="请先勾选确认已核对数据库迁移版本差异与兼容性风险"
        onCancel={() => {
          if (isRollingBack) return;
          setRollbackModal(null);
          setRiskAck(false);
          rollbackAction.clearError();
        }}
        onConfirm={() => {
          if (!rollbackModal || isRollingBack) return;
          void requestRollback(rollbackModal.planItem, isRiskStage);
        }}
        description={
          rollbackModal && (
            <div className="ch-form-stack">
              {rollbackModal.risk ? (
                <Callout tone="warn" title="检测到数据库迁移版本变化">
                  {rollbackModal.risk.risk_summary || "当前数据库迁移版本与回滚目标版本不一致，请先确认旧版代码是否兼容当前数据库结构，或配合备份还原操作。"}
                </Callout>
              ) : (
                <p style={{ margin: 0 }}>
                  确定为环境「{envName}」生成回滚部署计划？请先核对当前线上版本与目标回滚版本：
                </p>
              )}

              <KeyValueGrid
                items={[
                  {
                    label: "当前线上修订",
                    value: currentEnvRevision != null ? <span className="ch-mono">r{currentEnvRevision}</span> : "—",
                  },
                  {
                    label: "目标回滚修订",
                    value: <span className="ch-mono">r{rollbackModal.planItem.revision}</span>,
                  },
                  {
                    label: "当前线上版本",
                    value: currentReleaseInfo ? (
                      <span>
                        <strong>{currentReleaseInfo.heading}</strong>
                        {currentReleaseInfo.shortCommit && (
                          <span className="ch-code-inline" style={{ marginLeft: 6 }}>{currentReleaseInfo.shortCommit}</span>
                        )}
                      </span>
                    ) : "—",
                  },
                  {
                    label: "目标回滚版本",
                    value: targetReleaseInfo ? (
                      <span>
                        <strong>{targetReleaseInfo.heading}</strong>
                        {targetReleaseInfo.shortCommit && (
                          <span className="ch-code-inline" style={{ marginLeft: 6 }}>{targetReleaseInfo.shortCommit}</span>
                        )}
                      </span>
                    ) : "—",
                  },
                  ...(rollbackModal.planItem.config_revision_id ? [{
                    label: "目标配置修订",
                    value: <IdChip value={rollbackModal.planItem.config_revision_id} />,
                  }] : []),
                  ...(rollbackModal.planItem.operation_id ? [{
                    label: "目标历史操作",
                    value: <IdChip value={rollbackModal.planItem.operation_id} />,
                  }] : []),
                  ...(rollbackModal.risk ? [
                    {
                      label: "当前数据库版本",
                      value: rollbackModal.risk.current_database_revision ?? "无数据库",
                    },
                    {
                      label: "目标数据库版本",
                      value: rollbackModal.risk.target_database_revision ?? "无数据库",
                    },
                  ] : []),
                ]}
              />

              {rollbackModal.risk ? (
                <label className="ch-check" style={{ fontSize: 13 }}>
                  <input
                    type="checkbox"
                    checked={riskAck}
                    disabled={isRollingBack}
                    onChange={e => setRiskAck(e.target.checked)}
                  />
                  <span>我已核对数据库迁移版本差异与兼容性风险，确认生成此回滚计划。</span>
                </label>
              ) : (
                <p className="ch-muted" style={{ margin: 0 }}>
                  回滚计划生成后仍需在计划详情中批准才会执行；若检测到数据库迁移差异，将在下一步提示风险确认。
                </p>
              )}
              {rollbackAction.error && <ErrorNotice code={rollbackAction.error} prefix="生成回滚计划失败" />}
            </div>
          )
        }
      />
    </div>
  );
}
