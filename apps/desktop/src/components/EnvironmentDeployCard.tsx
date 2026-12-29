import { useEffect, useMemo, useState } from "react";
import { objectPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { STEP_KIND_LABELS } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { usePaginatedQuery } from "../lib/usePaginatedQuery";
import { useScopedQuery } from "../lib/useScopedQuery";
import { useUxMode } from "../lib/uxMode";
import "../styles/deploy.css";
import type {
  Deployment,
  DeploymentPlanPage,
  DeploymentPlanSummary,
  DeploymentReworkResult,
  EnvironmentView,
  InboxConfigNeeded,
  InboxPendingApproval,
  ProjectEnvironmentRef,
  ReleaseSummaryItem,
  TargetListItemView,
} from "../types";
import type { Hub } from "../useHub";
import { ApproveDeploymentModal } from "./ApproveDeploymentModal";
import { BackupViewer } from "./BackupViewer";
import { DeployedApp } from "./DeployedApp";
import {
  ATTENTION_PLAN_META,
  DeploymentAttentionCallout,
  effectivePlanState,
  pickAttentionPlan,
} from "./DeploymentAttentionCallout";
import { EnvironmentPlansTab } from "./EnvironmentPlansTab";
import { EnvironmentProbes } from "./EnvironmentProbes";
import { EnvironmentRestartsPanel } from "./EnvironmentRestartsPanel";
import { EnvironmentRuntimeSection } from "./EnvironmentRuntimeSection";
import { EnvironmentSecretsPanel } from "./EnvironmentSecretsPanel";
import { IconActivity, IconCheckCircle, IconChevronDown, IconRocket, IconServer, IconSliders, IconTerminal } from "./Icons";
import { ApprovalChangeDetails, ApprovalDiffButton } from "./InboxDeliveryCards";
import { MissingConfigForm } from "./MissingConfigForm";
import { ActionButton, Callout, ErrorNotice, IdChip, SegmentedControl, StatusBadge, TimeText } from "./Primitives";
import { ServiceLiveLogs } from "./ServiceLiveLogs";

const CHECK_LABELS: Record<string, string> = {
  https: "HTTPS 服务",
  archive: "制品归档",
  resources: "资源配额",
  configuration: "运行配置",
  callback: "节点回连",
  plan: "计划与环境",
};

const PROBE_LABELS: Record<string, string> = {
  current: "正常",
  stale: "结果过期",
  missing: "未配置",
  unknown: "待核对",
  executor_takeover_pending: "待新执行器采集",
};

const MONITORING_SHORT_LABELS: Record<string, string> = {
  pending_first_sample: "待首轮样本",
  passed: "观察通过",
  failed: "观察失败",
  gap: "监测缺口",
};

type CardTab = "status" | "secrets" | "restarts" | "plans" | "logs" | "backups";
type LogsSegment = "live" | "monitor";

const ACTIVE_PLAN_STATUSES = new Set([
  "awaiting_remote_agent",
  "execution_registered",
  "needs_reconciliation",
  "closeout_pending",
]);

function formatReleaseMeta(
  releaseId: string | null | undefined,
  releaseMap: Map<string, ReleaseSummaryItem>,
  fallbackTitle?: string | null,
  fallbackCommit?: string | null,
): { title: string; shortCommit: string; createdAt?: string } | null {
  if (!releaseId) return null;
  const rel = releaseMap.get(releaseId);
  const seq = rel?.sequence_number != null ? `#${rel.sequence_number}` : "";
  const commitStr = rel?.commit_sha ?? fallbackCommit ?? "";
  const shortCommit = commitStr ? commitStr.slice(0, 8) : "";
  const srcRev = rel?.source_revision_id ?? "";
  const fallback = !rel?.task_id
    ? (shortCommit ? `源码提交 ${shortCommit}` : srcRev ? `源码 ${shortenId(srcRev, 10)}` : shortenId(releaseId, 12, 6))
    : shortenId(releaseId, 12, 6);
  const rawTitle = rel?.task_title || fallbackTitle || fallback;
  return { title: seq ? `${seq} ${rawTitle}` : rawTitle, shortCommit, createdAt: rel?.created_at };
}

function ReleaseLinkTileValue({
  releaseId,
  meta,
  emptyText,
  onOpen,
}: {
  releaseId: string | null | undefined;
  meta: { title: string; shortCommit: string; createdAt?: string } | null;
  emptyText: string;
  onOpen: (id: string) => void;
}) {
  if (!releaseId || !meta) return <span className="ch-muted">{emptyText}</span>;
  return (
    <button
      type="button"
      className="ch-release-btn"
      title={`${meta.title}${meta.shortCommit ? ` · ${meta.shortCommit}` : ""}\n${releaseId}`}
      onClick={() => onOpen(releaseId)}
    >
      <span className="ch-release-main">{meta.title}</span>
      <span className="ch-release-sub">
        {meta.shortCommit && <span className="ch-code-inline">{meta.shortCommit}</span>}
        {meta.createdAt && <TimeText value={meta.createdAt} relativeOnly />}
      </span>
    </button>
  );
}

export function EnvironmentDeployCard({
  hub,
  projectId,
  envRef,
  initialEnvDetail,
  target,
  releaseItems = [],
  latestReleaseId,
  inboxApproval,
  inboxConfig,
  nav,
  onDeployOther,
  onConfigureEnvironment,
}: {
  hub: Hub;
  projectId: string;
  envRef: ProjectEnvironmentRef;
  initialEnvDetail?: EnvironmentView;
  target?: TargetListItemView;
  releaseItems?: ReleaseSummaryItem[];
  latestReleaseId?: string;
  inboxApproval?: InboxPendingApproval;
  inboxConfig?: InboxConfigNeeded;
  nav: AppNavigation;
  onDeployOther: (bindingId: string) => void;
  onConfigureEnvironment?: (bindingId: string, releaseId?: string) => void;
}) {
  const { isExpert } = useUxMode();
  const [opsExpanded, setOpsExpanded] = useState(false);
  const [tab, setTab] = useState<CardTab>("status");
  const [logsSegment, setLogsSegment] = useState<LogsSegment>("live");
  const [approveModalOpen, setApproveModalOpen] = useState(false);
  const [probesReload, setProbesReload] = useState(0);
  const [reworkNotice, setReworkNotice] = useState<DeploymentReworkResult | null>(null);

  const showOpsConsole = isExpert || opsExpanded;
  const activeTab: CardTab = showOpsConsole ? tab : "status";

  const reworkAction = useCommandAction(hub);
  const bindingId = envRef.binding_id;
  const envRev = (hub.domainRevs.environmentById[bindingId] ?? 0) + hub.domainRevs.environments;
  const deployRev = hub.domainRevs.deployments;

  const envDetailQuery = useScopedQuery<EnvironmentView>({
    hub,
    route: objectPath(projectId, "environments", bindingId),
    enabled: Boolean(projectId && bindingId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0env\0${bindingId}`,
    deps: [envRev, deployRev, envRef.revision ?? 0, envRef.active_operation_id ?? ""],
  });
  const envDetail = envDetailQuery.data ?? initialEnvDetail ?? null;

  const recentPlanParams = useMemo(() => ({ binding_id: bindingId }), [bindingId]);
  const recentPlansQuery = usePaginatedQuery<DeploymentPlanSummary, DeploymentPlanPage>({
    hub,
    path: projectId ? `/api/projects/${encodeURIComponent(projectId)}/deployment-plans` : "",
    params: recentPlanParams,
    limit: 8,
    enabled: Boolean(projectId && bindingId && hub.availableActions.includes("resource.read")),
    refreshKey: deployRev + envRev,
    getId: item => item.object_id,
    deletedIds: hub.deletedIdsOf("deployment_plan"),
  });
  const envPlans = recentPlansQuery.items;
  const plansTotalCount = recentPlansQuery.totalCount ?? envPlans.length;

  const releaseMap = useMemo(
    () => new Map(releaseItems.map(item => [item.object_id, item])),
    [releaseItems],
  );

  const runtime = envDetail?.runtime ?? null;
  const runningPlan = envPlans.find(p =>
    p.cancellation_status !== "stopped" && (
      ACTIVE_PLAN_STATUSES.has(p.status)
      || p.cancellation_status === "cancel_requested"
      || Boolean(envDetail?.active_operation_id && p.operation_id === envDetail.active_operation_id)
      || Boolean(runtime?.target_plan_id && p.object_id === runtime.target_plan_id && runtime.active_operation_id)
    ),
  );
  const currentEnvRevision = envDetail?.environment_revision ?? envRef.revision ?? 0;
  const currentConfigRevision = envDetail?.config_revision ?? runtime?.adopted_config_revision ?? 0;
  const attentionPlan = pickAttentionPlan(envPlans, envDetail?.active_operation_id ?? envRef.active_operation_id);

  const confirmedPlanId = runtime?.confirmed_plan_id
    ?? (runtime?.confirmed_operation_id
      ? envPlans.find(p => p.operation_id === runtime.confirmed_operation_id)?.object_id
      : undefined)
    ?? envPlans.find(p => p.status === "succeeded")?.object_id;

  const activeDeploymentQuery = useScopedQuery<Deployment>({
    hub,
    route: runningPlan ? objectPath(projectId, "deployment-plans", runningPlan.object_id) : undefined,
    enabled: Boolean(projectId && runningPlan),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0running-plan\0${runningPlan?.object_id ?? ""}`,
    deps: [envRev, deployRev, runningPlan?.status ?? "", runningPlan?.operation_id ?? ""],
  });
  const activeDeployment = runningPlan ? (activeDeploymentQuery.data ?? null) : null;

  const attentionDeploymentQuery = useScopedQuery<Deployment>({
    hub,
    route: attentionPlan ? objectPath(projectId, "deployment-plans", attentionPlan.object_id) : undefined,
    enabled: Boolean(projectId && attentionPlan),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0attention-plan\0${attentionPlan?.object_id ?? ""}`,
    deps: [envRev, deployRev, attentionPlan?.status ?? "", attentionPlan?.operation_id ?? ""],
  });
  const attentionDeployment = attentionPlan ? (attentionDeploymentQuery.data ?? null) : null;

  const liveDeploymentQuery = useScopedQuery<Deployment>({
    hub,
    route: confirmedPlanId ? objectPath(projectId, "deployment-plans", confirmedPlanId) : undefined,
    enabled: Boolean(projectId && confirmedPlanId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0live-plan\0${confirmedPlanId ?? ""}`,
    deps: [envRev, deployRev, runtime?.confirmed_operation_id ?? ""],
  });
  const liveDeployment = confirmedPlanId ? (liveDeploymentQuery.data ?? null) : null;

  const activeDeploymentInFlight = Boolean(
    activeDeployment
    && (ACTIVE_PLAN_STATUSES.has(activeDeployment.status) || activeDeployment.cancellation_status === "cancel_requested"),
  );
  const isDeploying = Boolean(
    envDetail?.active_operation_id || envRef.active_operation_id || activeDeploymentInFlight || runningPlan,
  );

  const reloadEnvDetail = envDetailQuery.reload;
  const reloadActiveDeployment = activeDeploymentQuery.reload;
  const reloadAttentionDeployment = attentionDeploymentQuery.reload;
  const refreshRecentPlans = recentPlansQuery.refresh;
  const hasRunningPlan = Boolean(runningPlan);
  const hasAttentionPlan = Boolean(attentionPlan);

  useEffect(() => {
    if (!isDeploying || !hub.generation || hub.connection === "disconnected" || hub.connection === "revoked") return;
    const onFocus = () => {
      reloadEnvDetail();
      refreshRecentPlans();
      if (hasRunningPlan) reloadActiveDeployment();
      if (hasAttentionPlan) reloadAttentionDeployment();
    };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, [
    isDeploying, hub.generation, hub.connection, reloadEnvDetail, refreshRecentPlans,
    reloadActiveDeployment, reloadAttentionDeployment, hasRunningPlan, hasAttentionPlan,
  ]);

  const envName = envDetail?.value?.environment_id ?? envRef.environment_id ?? shortenId(bindingId, 14, 4);
  const targetName = envDetail?.value?.target_id ?? envRef.target_id ?? "未绑定节点";
  const isMixedVersion = runtime?.version_status === "mixed";
  const confirmedReleaseId = runtime
    ? (isMixedVersion ? null : (runtime.confirmed_release_id ?? runtime.effective_release_id ?? null))
    : (envDetail?.observation?.state?.release_id ?? envRef.live_release_id ?? null);
  const hasDeployedVersion = Boolean(
    confirmedReleaseId
    || isMixedVersion
    || currentEnvRevision > 0
    || runtime?.version_status === "confirmed",
  );

  const activeTargetReleaseId = runtime?.active_operation_id ? (runtime.target_release_id ?? null) : null;
  const activeDeliveryId = envDetail?.active_delivery_id ?? runtime?.active_delivery_id ?? envRef.active_delivery_id ?? null;
  const confirmedDeliveryId = envDetail?.confirmed_delivery_id ?? runtime?.confirmed_delivery_id ?? envRef.confirmed_delivery_id ?? null;
  const primaryDeliveryId = activeDeliveryId || confirmedDeliveryId;
  const obsStatus = runtime?.observation_status ?? envDetail?.observation_status ?? envRef.observation_status ?? "missing";
  const nodeOnline = target ? target.heartbeat_status === "online" : obsStatus === "current";
  const hasNewerRelease = !!latestReleaseId && !isMixedVersion && latestReleaseId !== confirmedReleaseId;
  const latestReleaseItem = latestReleaseId ? releaseMap.get(latestReleaseId) : undefined;
  const isUpToDate = Boolean(
    !isMixedVersion
    && !activeTargetReleaseId
    && confirmedReleaseId
    && latestReleaseId
    && confirmedReleaseId === latestReleaseId,
  );
  const deployPrimaryLabel = !hasDeployedVersion
    ? "首次部署"
    : hasNewerRelease
      ? (latestReleaseItem?.sequence_number != null ? `升级到 #${latestReleaseItem.sequence_number}` : "升级到最新版本")
      : "切换/更新版本";

  const runtimeServiceEntries = Object.values(runtime?.services ?? {});
  const obsServiceEntries = Object.entries(envDetail?.observation?.state?.services ?? {});
  const serviceNames = runtimeServiceEntries.length > 0
    ? runtimeServiceEntries.map(s => s.service)
    : obsServiceEntries.length > 0
      ? obsServiceEntries.map(([name]) => name)
      : (liveDeployment?.plan.value.step_inputs.service_update.order ?? []);
  const runningServiceCount = runtimeServiceEntries.length > 0
    ? runtimeServiceEntries.filter(s => s.state === "running").length
    : obsServiceEntries.filter(([, s]) => s.state === "running").length;
  const totalServiceCount = runtimeServiceEntries.length > 0 ? runtimeServiceEntries.length : obsServiceEntries.length;

  const attentionStatus = attentionPlan ? effectivePlanState(attentionPlan) : null;
  const attentionMeta = attentionStatus ? ATTENTION_PLAN_META[attentionStatus] : undefined;

  const currentReleaseMeta = formatReleaseMeta(confirmedReleaseId, releaseMap);
  const activeTargetMeta = formatReleaseMeta(activeTargetReleaseId, releaseMap);
  const latestReleaseMeta = formatReleaseMeta(latestReleaseId, releaseMap);
  const approvalReleaseMeta = inboxApproval
    ? formatReleaseMeta(inboxApproval.release_id, releaseMap, inboxApproval.task_title, inboxApproval.source_commit)
    : null;
  const approvalReleaseLabel = approvalReleaseMeta
    ? `${approvalReleaseMeta.title}${approvalReleaseMeta.shortCommit ? ` · ${approvalReleaseMeta.shortCommit}` : ""}`
    : undefined;

  const secondaryBadge = attentionStatus && attentionMeta
    ? { value: attentionStatus, label: attentionMeta.badge }
    : inboxApproval
      ? { value: "approval_pending", label: "待批准" }
      : inboxConfig
        ? { value: "blocked", label: "缺配置" }
        : obsStatus === "executor_takeover_pending"
          ? { value: "executor_takeover_pending", label: "待新执行器采集" }
          : isMixedVersion
            ? { value: "mixed", label: "混合版本" }
            : isDeploying
              ? { value: "running", label: "部署中" }
              : null;

  const approveLockKey = inboxApproval ? `plan:${inboxApproval.plan_id}:approve` : `env:${bindingId}:approve`;
  const approveDisabledReason = inboxApproval
    ? (!inboxApproval.can_approve ? "没有批准部署的权限" : hub.whyCannot("deployment.approve", approveLockKey))
    : undefined;

  const attentionReworkLockKey = attentionPlan ? `plan:${attentionPlan.object_id}:rework` : `env:${bindingId}:rework`;
  const approvalReworkLockKey = inboxApproval ? `plan:${inboxApproval.plan_id}:rework` : `env:${bindingId}:rework`;
  const attentionReworking = reworkAction.isRunning(attentionReworkLockKey) || hub.isBusy(attentionReworkLockKey);
  const approvalReworking = reworkAction.isRunning(approvalReworkLockKey) || hub.isBusy(approvalReworkLockKey);
  const reworkDisabledReasonFor = (lockKey: string) =>
    hub.whyCannot("project.manage", lockKey)
    ?? hub.whyCannot("task.command", lockKey)
    ?? hub.whyCannot("workspace.write", lockKey);

  const startDeploymentRework = async (planId: string) => {
    const lockKey = `plan:${planId}:rework`;
    if (reworkAction.isRunning(lockKey) || hub.isBusy(lockKey)) return;
    setReworkNotice(null);
    const outcome = await reworkAction.run(
      `${objectPath(projectId, "deployment-plans", planId)}/rework`,
      {},
      "POST",
      { lockKey, actionKey: lockKey },
    );
    if (outcome.ok && outcome.receipt?.result) {
      const rework = outcome.receipt.result as unknown as DeploymentReworkResult;
      void hub.refresh();
      void hub.refreshInbox();
      if (rework.task_id) nav.openTask(rework.task_id, "overview");
      else setReworkNotice(rework);
    }
  };

  const envBaseRoute = objectPath(projectId, "environments", bindingId);
  const activeReleaseForSlots = confirmedReleaseId ?? latestReleaseId ?? inboxApproval?.release_id ?? inboxConfig?.release_id ?? null;
  const showLiveDeployedApp = Boolean(
    liveDeployment
    && liveDeployment.status === "succeeded"
    && (runtime
      ? runtime.version_status === "confirmed" && runtime.confirmed_plan_id === liveDeployment.plan.object_id
      : liveDeployment.execution_revision === liveDeployment.environment_revision),
  );

  const openOpsTab = (targetTab: CardTab) => {
    setOpsExpanded(true);
    setTab(targetTab);
    if (targetTab === "logs" && logsSegment === "monitor") setProbesReload(n => n + 1);
  };

  const hasSavedConfigPendingDeploy = Boolean(
    currentConfigRevision > 0
    && runtime?.adopted_config_revision_id
    && runtime.adopted_config_revision_id !== runtime.confirmed_config_revision_id,
  );

  const monitoringSummaryText = envDetail?.monitoring_observation
    ? `${MONITORING_SHORT_LABELS[envDetail.monitoring_observation.status] ?? envDetail.monitoring_observation.status}${
      envDetail.monitoring_observation.required_probe_keys.length > 0
        ? ` (${envDetail.monitoring_observation.passed_probe_keys.length}/${envDetail.monitoring_observation.required_probe_keys.length})`
        : ""
    }`
    : envDetail?.probe_coverage
      ? `机内 ${PROBE_LABELS[envDetail.probe_coverage.internal_http] ?? envDetail.probe_coverage.internal_http} · 机外 ${PROBE_LABELS[envDetail.probe_coverage.external_http] ?? envDetail.probe_coverage.external_http}`
      : null;

  return (
    <article className="ch-detail-pane">
      <div className={`ch-detail-header${showOpsConsole ? "" : " no-tabs"}`}>
        <div className="ch-detail-title-bar ch-env-header-bar">
          <div className="ch-detail-heading ch-flex-1">
            <h2 className="ch-detail-title ch-env-detail-title">
              <IconServer size={15} />
              <span className="ch-truncate" title={envName}>{envName}</span>
              <StatusBadge
                value={nodeOnline ? "online" : target?.heartbeat_status ?? obsStatus}
                label={nodeOnline ? "在线" : obsStatus === "stale" ? "心跳过期" : "离线"}
                domain="deployment"
              />
              {secondaryBadge && (
                <StatusBadge value={secondaryBadge.value} label={secondaryBadge.label} domain="deployment" />
              )}
            </h2>
            <div className="ch-detail-subtitle">
              <span className="ch-mono">{targetName}</span>
              {target?.display_host && (
                <>
                  <span>·</span>
                  <span className="ch-mono">{target.display_host}</span>
                </>
              )}
              {isExpert && target?.platform && (
                <>
                  <span>·</span>
                  <span className="ch-mono">{target.platform}</span>
                </>
              )}
              {isExpert && (
                <>
                  <span>·</span>
                  <span>
                    {hasDeployedVersion
                      ? <>修订 <span className="ch-mono">r{currentEnvRevision}</span></>
                      : "尚未部署"}
                  </span>
                </>
              )}
              {isExpert && primaryDeliveryId && (
                <>
                  <span>·</span>
                  <IdChip
                    value={primaryDeliveryId}
                    label={activeDeliveryId ? "当前交付" : "已确认交付"}
                    onClick={() => nav.openDelivery(primaryDeliveryId)}
                  />
                </>
              )}
              {isExpert && envDetail?.observation?.observed_at && (
                <>
                  <span>·</span>
                  <span>上报 <TimeText value={envDetail.observation.observed_at} relativeOnly /></span>
                </>
              )}
            </div>
          </div>

          <div className="ch-env-header-actions">
            {primaryDeliveryId && (
              <button type="button" className="ch-btn ch-btn-sm ch-btn-ghost" onClick={() => nav.openDelivery(primaryDeliveryId)}>
                交付进度
              </button>
            )}
            <button type="button" className="ch-btn ch-btn-sm ch-btn-ghost" onClick={() => nav.goPage("incidents")}>
              项目故障
            </button>
            {onConfigureEnvironment && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => onConfigureEnvironment(bindingId, activeReleaseForSlots ?? undefined)}
              >
                运行配置
              </button>
            )}
            <button
              type="button"
              className="ch-btn ch-btn-sm ch-btn-primary"
              onClick={() => onDeployOther(bindingId)}
            >
              <IconRocket size={12} />
              <span>{deployPrimaryLabel}</span>
            </button>
          </div>
        </div>

        {showOpsConsole && (
          <div className="ch-row-between ch-row-wrap">
            <div className="ch-tabs" role="tablist" aria-label="环境详情视图">
              <button type="button" role="tab" className="ch-tab" aria-selected={activeTab === "status"} onClick={() => setTab("status")}>
                <span>状态与部署</span>
                {(inboxApproval || inboxConfig || attentionPlan) && <span className="ch-tab-dot" />}
              </button>
              <button type="button" role="tab" className="ch-tab" aria-selected={activeTab === "secrets"} onClick={() => setTab("secrets")}>
                <span>密钥与配置</span>
              </button>
              <button type="button" role="tab" className="ch-tab" aria-selected={activeTab === "restarts"} onClick={() => setTab("restarts")}>
                <span>服务重启</span>
              </button>
              <button type="button" role="tab" className="ch-tab" aria-selected={activeTab === "plans"} onClick={() => setTab("plans")}>
                <span>部署与回滚</span>
                {plansTotalCount > 0 && <span className="ch-tab-badge">{plansTotalCount}</span>}
              </button>
              <button
                type="button"
                role="tab"
                className="ch-tab"
                aria-selected={activeTab === "logs"}
                onClick={() => { setTab("logs"); if (logsSegment === "monitor") setProbesReload(n => n + 1); }}
              >
                <span>实时日志</span>
              </button>
              <button type="button" role="tab" className="ch-tab" aria-selected={activeTab === "backups"} onClick={() => setTab("backups")}>
                <span>数据备份</span>
              </button>
            </div>
            {!isExpert && (
              <button
                type="button"
                className="ch-btn ch-btn-xs ch-btn-ghost"
                onClick={() => { setOpsExpanded(false); setTab("status"); }}
              >
                收起运维
              </button>
            )}
          </div>
        )}
      </div>

      <div className="ch-detail-scroll">
        {activeTab === "status" ? (
          <>
            <div className="ch-env-overview-strip">
              <div className="ch-env-overview-cell is-primary">
                <div className="ch-env-overview-head">
                  <span className="ch-stat-label">当前运行版本</span>
                  {isUpToDate && <span className="ch-env-fresh-tag">已是最新</span>}
                </div>
                <div className="ch-stat-value">
                  {isMixedVersion ? (
                    <StatusBadge value="mixed" label="混合版本" domain="deployment" />
                  ) : runtime?.version_status === "unknown" ? (
                    <StatusBadge value="unknown" label="版本待核实" domain="deployment" />
                  ) : (
                    <ReleaseLinkTileValue
                      releaseId={confirmedReleaseId}
                      meta={currentReleaseMeta}
                      emptyText="尚未部署"
                      onOpen={id => nav.openRelease(id)}
                    />
                  )}
                </div>
                {activeTargetReleaseId && activeTargetMeta && (
                  <button
                    type="button"
                    className="ch-env-upgrade-pill"
                    onClick={() => nav.openRelease(activeTargetReleaseId)}
                  >
                    <span className="ch-truncate">部署中：{activeTargetMeta.title}</span>
                  </button>
                )}
                {!activeTargetReleaseId && hasNewerRelease && latestReleaseId && latestReleaseMeta && (
                  <button
                    type="button"
                    className="ch-env-upgrade-pill"
                    title={`查看新版本 ${latestReleaseMeta.title}`}
                    onClick={() => nav.openRelease(latestReleaseId)}
                  >
                    <span className="ch-truncate">可升级至 {latestReleaseMeta.title}</span>
                  </button>
                )}
              </div>

              <div className="ch-env-overview-cell">
                <span className="ch-stat-label">运行状态</span>
                <div className="ch-stat-value">
                  {totalServiceCount > 0 ? (
                    <span className="ch-env-status-value">
                      <span
                        className={`ch-env-dot ${
                          runningServiceCount === totalServiceCount
                            ? "online"
                            : runningServiceCount > 0
                              ? "warn"
                              : "danger"
                        }`}
                      />
                      <span>{runningServiceCount} / {totalServiceCount} 运行中</span>
                    </span>
                  ) : (
                    <span className="ch-muted">暂无运行服务</span>
                  )}
                </div>
                {showOpsConsole && monitoringSummaryText && (
                  <span className="ch-field-hint ch-truncate" title={monitoringSummaryText}>
                    探测：{monitoringSummaryText}
                  </span>
                )}
              </div>

              <div className="ch-env-overview-cell">
                <span className="ch-stat-label">运行配置</span>
                <div className="ch-stat-value">
                  {currentConfigRevision > 0 ? (
                    <span className="ch-mono">配置 v{currentConfigRevision}</span>
                  ) : (
                    <span className="ch-muted">尚未配置</span>
                  )}
                </div>
                {currentConfigRevision > 0 && (
                  <span className={`ch-env-config-state ${!hasDeployedVersion || hasSavedConfigPendingDeploy ? "warn" : "ok"}`}>
                    {!hasDeployedVersion
                      ? "待首次部署生效"
                      : hasSavedConfigPendingDeploy
                        ? "有未部署变更"
                        : "与线上一致"}
                  </span>
                )}
              </div>
            </div>

            {envDetailQuery.refreshError && (
              <ErrorNotice
                tone="warn"
                code={envDetailQuery.refreshError}
                prefix="后台刷新环境状态失败（仍显示上次结果）"
                action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadEnvDetail}>重试</button>}
              />
            )}
            {activeDeploymentQuery.refreshError && (
              <ErrorNotice
                tone="warn"
                code={activeDeploymentQuery.refreshError}
                prefix="后台刷新部署进度失败（仍显示上次结果）"
                action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadActiveDeployment}>重试</button>}
              />
            )}

            {!showOpsConsole && isMixedVersion && (
              <Callout
                tone="warn"
                title="当前环境存在混合版本"
                action={
                  <button type="button" className="ch-btn ch-btn-sm" onClick={() => openOpsTab("status")}>
                    展开逐服务对照
                  </button>
                }
              >
                不同服务正在运行不同 Release 或配置修订，展开专家运维视图可逐服务核对来源与执行回滚。
              </Callout>
            )}

            {attentionPlan && (
              <DeploymentAttentionCallout
                plan={attentionPlan}
                deployment={attentionDeployment}
                nav={nav}
                reworking={attentionReworking}
                reworkDisabledReason={reworkDisabledReasonFor(attentionReworkLockKey)}
                onRework={() => { void startDeploymentRework(attentionPlan.object_id); }}
              />
            )}
            {attentionPlan && !inboxApproval && reworkAction.error && (
              <ErrorNotice code={reworkAction.error} prefix="发起返工修复失败" />
            )}
            {reworkNotice && (
              <Callout
                tone="info"
                title={
                  reworkNotice.category === "environment_config"
                    ? "定位为环境配置问题（无需新建代码返工任务）"
                    : reworkNotice.category === "node_or_capacity"
                      ? "定位为节点或资源容量问题"
                      : "已处理部署失败分流"
                }
                action={
                  reworkNotice.category === "environment_config" && onConfigureEnvironment ? (
                    <button
                      type="button"
                      className="ch-btn ch-btn-sm ch-btn-primary"
                      onClick={() => onConfigureEnvironment(bindingId, reworkNotice.release_id)}
                    >
                      去调整运行配置
                    </button>
                  ) : (
                    <button type="button" className="ch-btn ch-btn-sm" onClick={() => setReworkNotice(null)}>知道了</button>
                  )
                }
              >
                <div>{reworkNotice.summary}</div>
                {reworkNotice.recommended_action && (
                  <div className="ch-muted ch-mt-xs">建议操作：{reworkNotice.recommended_action}</div>
                )}
              </Callout>
            )}

            {showLiveDeployedApp && liveDeployment && (
              <DeployedApp hub={hub} deployment={liveDeployment} />
            )}

            {activeDeployment && (
              <div className="ch-card-subtle">
                <div className="ch-section-head">
                  <div className="ch-row">
                    <strong>正在执行部署</strong>
                    <StatusBadge value={activeDeployment.status} domain="deployment" />
                  </div>
                  <div className="ch-btn-group">
                    {activeDeployment.delivery_id && (
                      <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDelivery(activeDeployment.delivery_id!)}>
                        交付进度
                      </button>
                    )}
                    <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(activeDeployment.plan.object_id)}>
                      查看步骤详情
                    </button>
                  </div>
                </div>
                <div className="ch-workflow-steps">
                  {activeDeployment.step_progress.map((step, idx) => (
                    <span key={step.step_id} className="ch-inline-row">
                      <span className={`ch-step-pill ${step.status === "succeeded" ? "done" : step.status === "running" || step.status === "permit_issued" ? "active" : step.status === "failed_known" || step.status === "unknown" ? "warn" : "pending"}`}>
                        <span className="ch-step-pill-num">{idx + 1}</span>
                        <span>{STEP_KIND_LABELS[step.step_id] ?? step.step_id}</span>
                      </span>
                      {idx < activeDeployment.step_progress.length - 1 && <span className="ch-step-sep">→</span>}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {inboxApproval && (
              <div className="ch-env-approval-box">
                <div className="ch-section-head ch-row-wrap">
                  <div className="ch-row ch-row-wrap">
                    <strong>
                      待批准部署：{approvalReleaseMeta?.title ?? inboxApproval.task_title ?? `源码 ${inboxApproval.source_commit.slice(0, 8)}`}
                    </strong>
                    <StatusBadge
                      value={inboxApproval.readiness_ready ? "passed" : inboxApproval.readiness ? "failed" : "pending"}
                      label={inboxApproval.readiness_ready ? "预检通过" : inboxApproval.readiness ? "预检未通过" : "待预检"}
                      domain="deployment"
                    />
                  </div>
                  <div className="ch-btn-group">
                    {inboxApproval.delivery_id && (
                      <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDelivery(inboxApproval.delivery_id!)}>
                        交付进度
                      </button>
                    )}
                    {inboxApproval.task_id && <ApprovalDiffButton hub={hub} nav={nav} taskId={inboxApproval.task_id} />}
                    <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(inboxApproval.plan_id)}>
                      计划详情
                    </button>
                    {!inboxApproval.readiness_ready && inboxApproval.readiness && (
                      <ActionButton
                        size="sm"
                        disabled={!!reworkDisabledReasonFor(approvalReworkLockKey) || approvalReworking}
                        disabledReason={reworkDisabledReasonFor(approvalReworkLockKey)}
                        onClick={() => { void startDeploymentRework(inboxApproval.plan_id); }}
                      >
                        <span>{approvalReworking ? "正在创建修复任务…" : "交由 Agent 返工修复"}</span>
                      </ActionButton>
                    )}
                    <ActionButton
                      variant="primary"
                      size="sm"
                      disabled={!!approveDisabledReason}
                      disabledReason={approveDisabledReason}
                      onClick={() => setApproveModalOpen(true)}
                    >
                      <IconCheckCircle size={13} />
                      <span>批准部署</span>
                    </ActionButton>
                  </div>
                </div>

                <p className="ch-md-p">{inboxApproval.change_summary}</p>
                <div className="ch-inbox-meta-row">
                  <span>提交 <span className="ch-code-inline">{inboxApproval.source_commit.slice(0, 8)}</span></span>
                  {inboxApproval.services && inboxApproval.services.length > 0 && (
                    <span>影响服务：{inboxApproval.services.join("、")}</span>
                  )}
                  <span>
                    {inboxApproval.has_database_migration
                      ? `数据库迁移：${inboxApproval.from_database_revision ?? "空"} → ${inboxApproval.target_database_revision}`
                      : "无数据库迁移"}
                  </span>
                </div>

                <ApprovalChangeDetails item={inboxApproval} />

                {inboxApproval.readiness && (
                  <details className="ch-disclosure" open={!inboxApproval.readiness_ready}>
                    <summary>
                      <span>
                        预检明细（{inboxApproval.readiness.checks.filter(c => c.passed).length}/{inboxApproval.readiness.checks.length} 通过）
                      </span>
                      <IconChevronDown size={13} />
                    </summary>
                    <div className="ch-disclosure-body ch-checklist">
                      {inboxApproval.readiness.checks.map((chk, idx) => (
                        <div key={`${chk.kind}-${chk.role ?? idx}`} className="ch-check-row">
                          <span>
                            <strong>{CHECK_LABELS[chk.kind] ?? chk.kind}</strong>
                            {chk.role ? ` · ${chk.role}` : ""}：{chk.detail}
                          </span>
                          <StatusBadge value={chk.passed ? "passed" : "failed"} label={chk.passed ? "通过" : "未通过"} domain="deployment" />
                        </div>
                      ))}
                    </div>
                  </details>
                )}
                {reworkAction.error && <ErrorNotice code={reworkAction.error} prefix="发起返工修复失败" />}
              </div>
            )}

            {inboxConfig && (
              <div className="ch-card-subtle">
                <div className="ch-section-head">
                  <strong>
                    新版本需要补充配置：{inboxConfig.task_title ?? (inboxConfig.source_revision_id ? `源码 ${shortenId(inboxConfig.source_revision_id, 10)}` : shortenId(inboxConfig.release_id, 12, 6))}
                  </strong>
                  {inboxConfig.delivery_id && (
                    <IdChip value={inboxConfig.delivery_id} label="交付" onClick={() => nav.openDelivery(inboxConfig.delivery_id!)} />
                  )}
                </div>
                <p className="ch-muted">{inboxConfig.summary}</p>
                <MissingConfigForm
                  hub={hub}
                  projectId={projectId}
                  bindingId={bindingId}
                  releaseId={inboxConfig.release_id}
                  deliveryId={inboxConfig.delivery_id}
                  todoId={inboxConfig.todo_id}
                  missingParameters={inboxConfig.missing_parameters ?? []}
                  missingSecretSlots={inboxConfig.missing_secret_slots ?? []}
                  missingConfigFiles={inboxConfig.missing_config_files ?? []}
                  initialResources={envDetail?.resources ?? null}
                  availableCapacity={envDetail?.available_capacity ?? null}
                  envDetail={envDetail}
                  disabledReason={!inboxConfig.can_manage ? "需要项目管理权限" : hub.whyCannot("project.manage")}
                />
              </div>
            )}

            {showOpsConsole && envDetail?.runtime && (
              <div className="ch-card-subtle">
                <EnvironmentRuntimeSection detail={envDetail} nav={nav} releaseMap={releaseMap} />
              </div>
            )}

            {!hasDeployedVersion && !inboxApproval && !inboxConfig && !activeDeployment && !attentionPlan && !liveDeployment && (
              <div className="ch-card-subtle ch-row-between ch-row-wrap">
                <span className="ch-muted">尚未部署版本，点击右侧「首次部署」选择已打包版本。</span>
                <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => onDeployOther(bindingId)}>
                  <IconRocket size={12} />
                  <span>{deployPrimaryLabel}</span>
                </button>
              </div>
            )}

            {!showOpsConsole && (
              <button
                type="button"
                className="ch-env-ops-toggle"
                aria-expanded={false}
                onClick={() => openOpsTab("status")}
              >
                <span className="ch-env-ops-toggle-left">
                  <IconSliders size={14} />
                  <strong>展开环境运维</strong>
                  <span className="ch-env-ops-hint">（密钥、日志、备份、回滚）</span>
                </span>
                <IconChevronDown size={14} />
              </button>
            )}
          </>
        ) : activeTab === "secrets" ? (
          <EnvironmentSecretsPanel
            hub={hub}
            projectId={projectId}
            bindingId={bindingId}
            envDetail={envDetail}
            activeReleaseId={activeReleaseForSlots}
            onChanged={() => { void hub.refreshInbox(); }}
          />
        ) : activeTab === "restarts" ? (
          <EnvironmentRestartsPanel
            hub={hub}
            nav={nav}
            projectId={projectId}
            bindingId={bindingId}
            envName={envName}
            environmentRevision={currentEnvRevision}
            envDetail={envDetail}
            services={serviceNames}
            onChanged={() => {
              reloadEnvDetail();
              void hub.refresh();
              void hub.refreshInbox();
            }}
          />
        ) : activeTab === "plans" ? (
          <EnvironmentPlansTab
            hub={hub}
            projectId={projectId}
            envName={envName}
            bindingId={bindingId}
            currentEnvRevision={currentEnvRevision}
            envDetail={envDetail}
            releaseItems={releaseItems}
            nav={nav}
            onDeployOther={onDeployOther}
            onOpenBackups={() => setTab("backups")}
          />
        ) : activeTab === "logs" ? (
          <div className="ch-form-stack">
            <div className="ch-logs-bar">
              <SegmentedControl<LogsSegment>
                ariaLabel="日志与监控视图"
                value={logsSegment}
                onChange={next => {
                  setLogsSegment(next);
                  if (next === "monitor") setProbesReload(n => n + 1);
                }}
                options={[
                  { value: "live", label: "实时日志", icon: <IconTerminal size={13} /> },
                  { value: "monitor", label: "探针与通知", icon: <IconActivity size={13} /> },
                ]}
              />
            </div>
            {logsSegment === "live" ? (
              <ServiceLiveLogs hub={hub} projectId={projectId} bindingId={bindingId} services={serviceNames} />
            ) : (
              <EnvironmentProbes
                hub={hub}
                route={`${envBaseRoute}/probes`}
                bindingId={bindingId}
                reload={probesReload}
                services={serviceNames}
              />
            )}
          </div>
        ) : (
          <BackupViewer
            hub={hub}
            projectId={projectId}
            bindingId={bindingId}
            envName={envName}
            environmentRevision={currentEnvRevision}
          />
        )}
      </div>

      {inboxApproval && (
        <ApproveDeploymentModal
          open={approveModalOpen}
          hub={hub}
          projectId={projectId}
          planId={inboxApproval.plan_id}
          environmentLabel={envName}
          releaseLabel={approvalReleaseLabel}
          onApproved={() => {
            reloadEnvDetail();
            refreshRecentPlans();
            void hub.refresh();
            void hub.refreshInbox();
          }}
          onClose={() => setApproveModalOpen(false)}
        />
      )}
    </article>
  );
}
