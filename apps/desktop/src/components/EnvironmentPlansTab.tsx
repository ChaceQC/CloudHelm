import { useMemo, useState } from "react";
import { objectPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { useCommandAction } from "../lib/useCommandAction";
import { usePaginatedQuery } from "../lib/usePaginatedQuery";
import "../styles/deploy.css";
import type {
  DeploymentPlanPage,
  DeploymentPlanSummary,
  EnvironmentConfigFileRef,
  EnvironmentView,
  ReleaseSummaryItem,
  ResourceVector,
  RollbackPlanResult,
} from "../types";
import type { Hub } from "../useHub";
import { IconPlan, IconRefresh, IconRocket } from "./Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";
import { type ReleaseHeadingInfo, RollbackPlanModal, type RollbackTargetSpec } from "./RollbackPlanModal";

function describeRelease(
  releaseId: string | null | undefined,
  releaseMap: Map<string, ReleaseSummaryItem>,
  fallbackTitle?: string | null,
): ReleaseHeadingInfo | null {
  if (!releaseId) return null;
  const rel = releaseMap.get(releaseId);
  const seq = rel?.sequence_number != null ? `#${rel.sequence_number}` : "";
  const shortCommit = rel?.commit_sha ? rel.commit_sha.slice(0, 8) : "";
  const srcRev = rel?.source_revision_id ?? "";
  const fallback = !rel?.task_id
    ? (shortCommit ? `源码提交 ${shortCommit}` : srcRev ? `源码 ${shortenId(srcRev, 10)}` : shortenId(releaseId, 12, 6))
    : shortenId(releaseId, 12, 6);
  const title = rel?.task_title || fallbackTitle || fallback;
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
  envDetail,
  releaseItems = [],
  nav,
  onDeployOther,
  onOpenBackups,
}: {
  hub: Hub;
  projectId: string;
  envName: string;
  bindingId: string;
  currentEnvRevision?: number;
  envDetail?: EnvironmentView | null;
  releaseItems?: ReleaseSummaryItem[];
  nav: AppNavigation;
  onDeployOther: (bindingId: string) => void;
  onOpenBackups?: () => void;
}) {
  const [rollingBackId, setRollingBackId] = useState("");
  const [plannedId, setPlannedId] = useState<string | null>(null);
  const [rollbackTarget, setRollbackTarget] = useState<RollbackTargetSpec | null>(null);
  const [rollbackResult, setRollbackResult] = useState<RollbackPlanResult | null>(null);
  const [pickedReleaseId, setPickedReleaseId] = useState("");

  const rollbackAction = useCommandAction(hub);
  const rollbackLockKey = `env:${bindingId}:rollback`;
  const isRollingBack = rollbackAction.isRunning(rollbackLockKey) || hub.isBusy(rollbackLockKey);

  const planParams = useMemo(() => ({ binding_id: bindingId }), [bindingId]);
  const envRev = hub.domainRevs.environmentById[bindingId] ?? 0;
  const plansQuery = usePaginatedQuery<DeploymentPlanSummary, DeploymentPlanPage>({
    hub,
    path: projectId ? `/api/projects/${encodeURIComponent(projectId)}/deployment-plans` : "",
    params: planParams,
    limit: 20,
    enabled: Boolean(projectId && bindingId && hub.availableActions.includes("resource.read")),
    refreshKey: hub.domainRevs.deployments + envRev,
    getId: item => item.object_id,
    deletedIds: hub.deletedIdsOf("deployment_plan"),
  });
  const plans = plansQuery.items;
  const totalPlans = plansQuery.totalCount ?? plans.length;

  const releaseMap = useMemo(
    () => new Map(releaseItems.map(item => [item.object_id, item])),
    [releaseItems],
  );

  const canManage = hub.can("project.manage", rollbackLockKey);
  const manageDisabledReason = hub.whyCannot("project.manage", rollbackLockKey);

  const liveConfirmedPlanId = envDetail?.runtime?.confirmed_plan_id ?? null;
  const liveConfirmedReleaseId = envDetail?.runtime?.confirmed_release_id
    ?? envDetail?.runtime?.effective_release_id
    ?? envDetail?.observation?.state?.release_id
    ?? null;
  const currentPlan = liveConfirmedPlanId
    ? plans.find(p => p.object_id === liveConfirmedPlanId)
    : plans.find(p => p.status === "succeeded");

  const validReleases = useMemo(
    () => releaseItems
      .filter(rel => rel.valid !== false && !rel.revoked_at)
      .map(rel => {
        const info = describeRelease(rel.object_id, releaseMap);
        const label = `${info?.heading ?? shortenId(rel.object_id, 12, 6)}${info?.shortCommit ? ` · ${info.shortCommit}` : ""}`;
        return {
          id: rel.object_id,
          label,
          isCurrent: Boolean(liveConfirmedReleaseId && rel.object_id === liveConfirmedReleaseId),
        };
      }),
    [releaseItems, releaseMap, liveConfirmedReleaseId],
  );

  const submitRollback = async (payload: {
    acknowledgeMigrationRisk: boolean;
    reason: string;
    parameters?: Record<string, string>;
    secretRefs?: Record<string, string>;
    configFiles?: Record<string, EnvironmentConfigFileRef>;
    resources?: ResourceVector | null;
    configRevisionId?: string | null;
  }) => {
    if (!rollbackTarget || isRollingBack) return;
    const targetReleaseId = rollbackTarget.kind === "release"
      ? pickedReleaseId
      : rollbackTarget.releaseId;
    if (!rollbackTarget.deploymentId && !targetReleaseId) return;

    setPlannedId(null);
    setRollingBackId(rollbackTarget.planItem?.object_id ?? "release-rollback");

    const body: Record<string, unknown> = {
      acknowledge_migration_risk: payload.acknowledgeMigrationRisk,
    };
    if (rollbackTarget.deploymentId) body.target_deployment_id = rollbackTarget.deploymentId;
    if (targetReleaseId) body.target_release_id = targetReleaseId;
    if (payload.configRevisionId) body.config_revision_id = payload.configRevisionId;
    if (payload.parameters) body.parameters = payload.parameters;
    if (payload.secretRefs) body.secret_refs = payload.secretRefs;
    if (payload.configFiles) body.config_files = payload.configFiles;
    if (payload.resources) body.resources = payload.resources;
    if (payload.reason) body.reason = payload.reason;

    const route = `${objectPath(projectId, "environments", bindingId)}/rollbacks`;
    try {
      const outcome = await rollbackAction.run(route, body, "POST", {
        lockKey: rollbackLockKey,
        actionKey: rollbackLockKey,
        suppressErrorToast: true,
      });
      const res = outcome.receipt?.result as unknown as RollbackPlanResult | undefined;
      if (res && typeof res.outcome === "string") {
        if (outcome.ok && res.outcome === "planned" && res.plan_id) {
          setRollbackTarget(null);
          setRollbackResult(null);
          setPlannedId(res.plan_id);
          plansQuery.refresh();
          void hub.refresh();
          void hub.refreshInbox();
          return;
        }
        if (
          res.outcome === "migration_risk_confirmation_required"
          || res.outcome === "config_needed"
          || res.outcome === "rejected"
        ) {
          rollbackAction.clearError();
          setRollbackResult(res);
          return;
        }
        rollbackAction.setError(res.code || "生成回滚计划未通过");
        return;
      }

      if (!outcome.ok && !outcome.error) {
        rollbackAction.setError("生成回滚计划未通过");
      }
    } finally {
      setRollingBackId("");
    }
  };

  const openDeploymentRollback = (planItem: DeploymentPlanSummary) => {
    rollbackAction.clearError();
    setRollbackResult(null);
    setRollbackTarget({
      kind: "deployment",
      planItem,
      releaseId: planItem.release_id ?? null,
      deploymentId: planItem.operation_id ?? null,
      configRevisionId: planItem.config_revision_id ?? null,
    });
  };

  const openReleaseRollback = () => {
    rollbackAction.clearError();
    setRollbackResult(null);
    const preferred = validReleases.find(r => !r.isCurrent) ?? validReleases[0];
    setPickedReleaseId(preferred?.id ?? "");
    setRollbackTarget({
      kind: "release",
      releaseId: preferred?.id ?? null,
    });
  };

  const currentReleaseInfo = describeRelease(
    liveConfirmedReleaseId ?? currentPlan?.release_id,
    releaseMap,
    currentPlan?.task_title,
  );
  const effectiveTargetReleaseId = rollbackResult?.target_release_id
    ?? (rollbackTarget?.kind === "release" ? pickedReleaseId : rollbackTarget?.releaseId)
    ?? null;
  const targetReleaseInfo = describeRelease(
    effectiveTargetReleaseId,
    releaseMap,
    rollbackTarget?.planItem?.task_title,
  );

  return (
    <div className="ch-form-stack">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <span className="ch-muted" style={{ fontSize: 12 }}>
          共 {totalPlans} 条针对「{envName}」的部署计划（应用回滚不动业务数据库，还原数据请前往「数据备份」）
        </span>
        <div className="ch-btn-group">
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={plansQuery.loading || plansQuery.refreshing}
            onClick={plansQuery.refresh}
          >
            <IconRefresh size={12} />
            <span>{plansQuery.refreshing ? "刷新中…" : "刷新"}</span>
          </button>
          <ActionButton
            size="sm"
            disabled={!canManage || validReleases.length === 0 || isRollingBack}
            disabledReason={
              manageDisabledReason
              ?? (validReleases.length === 0 ? "当前项目还没有可回滚的有效 Release" : undefined)
            }
            onClick={openReleaseRollback}
          >
            <IconRefresh size={12} />
            <span>按指定 Release 回滚</span>
          </ActionButton>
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

      {plansQuery.error && (
        <ErrorNotice
          code={plansQuery.error}
          prefix="读取部署计划列表失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={plansQuery.refresh}>重试</button>}
        />
      )}

      {!rollbackTarget && rollbackAction.error && <ErrorNotice code={rollbackAction.error} prefix="生成回滚计划失败" />}

      {plansQuery.loading && plans.length === 0 ? (
        <EmptyState icon={<IconPlan size={18} />} title="正在加载部署计划…" />
      ) : plans.length === 0 ? (
        <EmptyState
          icon={<IconPlan size={18} />}
          title="这个环境还没有部署计划"
          description="任务完成打包后会自动生成计划，也可以点「新建部署计划」或「按指定 Release 回滚」。"
        />
      ) : (
        <>
          <div className="ch-table-wrap">
            <table className="ch-table">
              <thead>
                <tr>
                  <th>目标版本</th>
                  <th>状态</th>
                  <th>计划 / 交付</th>
                  <th>操作 ID</th>
                  <th style={{ textAlign: "right" }}>操作</th>
                </tr>
              </thead>
              <tbody>
                {plans.map(planItem => {
                  const isSucceeded = planItem.status === "succeeded";
                  const isCurrent = Boolean(liveConfirmedPlanId && planItem.object_id === liveConfirmedPlanId);
                  const canRollbackRow = isSucceeded && Boolean(planItem.operation_id || planItem.release_id);
                  const rollbackDisabledReason = !canManage
                    ? manageDisabledReason
                    : isCurrent
                      ? "当前环境已确认运行此版本"
                      : undefined;
                  const relInfo = describeRelease(planItem.release_id, releaseMap, planItem.task_title);

                  return (
                    <tr key={planItem.object_id}>
                      <td>
                        {planItem.release_id && relInfo ? (
                          <button
                            type="button"
                            className="ch-release-btn"
                            title={`${relInfo.heading}${relInfo.shortCommit ? ` · ${relInfo.shortCommit}` : ""}\n${planItem.release_id}`}
                            onClick={() => nav.openRelease(planItem.release_id)}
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
                        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                          <StatusBadge
                            value={planItem.cancellation_status ?? planItem.status}
                            domain="deployment"
                          />
                          {isCurrent && isSucceeded && <span className="ch-code-tag">当前生效</span>}
                        </div>
                      </td>
                      <td>
                        <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                            <IdChip value={planItem.object_id} onClick={() => nav.openPlan(planItem.object_id)} />
                            {planItem.delivery_id && (
                              <IdChip value={planItem.delivery_id} label="交付" onClick={() => nav.openDelivery(planItem.delivery_id!)} />
                            )}
                          </div>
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
                              onClick={() => openDeploymentRollback(planItem)}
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
          {plansQuery.nextCursor && (
            <div style={{ display: "flex", justifyContent: "center" }}>
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                disabled={plansQuery.loadingMore}
                onClick={() => { void plansQuery.loadMore(); }}
              >
                {plansQuery.loadingMore ? "加载中…" : `加载更多计划（已显示 ${plans.length} / ${totalPlans}）`}
              </button>
            </div>
          )}
        </>
      )}

      <RollbackPlanModal
        open={rollbackTarget !== null}
        hub={hub}
        projectId={projectId}
        envName={envName}
        bindingId={bindingId}
        currentEnvRevision={currentEnvRevision}
        envDetail={envDetail}
        target={rollbackTarget}
        result={rollbackResult}
        currentReleaseInfo={currentReleaseInfo}
        targetReleaseInfo={targetReleaseInfo}
        availableReleases={validReleases}
        selectedReleaseId={pickedReleaseId}
        onSelectReleaseId={setPickedReleaseId}
        busy={isRollingBack}
        error={rollbackAction.error}
        onClose={() => {
          if (isRollingBack) return;
          setRollbackTarget(null);
          setRollbackResult(null);
          rollbackAction.clearError();
        }}
        onSubmit={payload => { void submitRollback(payload); }}
        onOpenBackups={onOpenBackups}
      />
    </div>
  );
}
