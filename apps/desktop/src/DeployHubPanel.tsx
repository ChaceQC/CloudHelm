import { lazy, Suspense, useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { EnvironmentDeployCard } from "./components/EnvironmentDeployCard";
import { QuickFlowModal, type QuickFlowKind } from "./components/flow-launcher/QuickFlowModal";
import { useRegisterFlowRuntime } from "./components/flow-launcher/runtimeBridge";
import { IconFileCheck, IconPackage, IconPlus, IconRefresh, IconRocket, IconSearch, IconServer } from "./components/Icons";
import { ActionButton, EmptyState, ErrorNotice, IdChip, StatusBadge, TimeText } from "./components/Primitives";
import { RemoteSshBootstrapModal } from "./components/RemoteSshBootstrapModal";
import { ResizablePane } from "./components/ResizablePane";
import { shortenId } from "./lib/format";
import type { AppNavigation, DeployJumpTarget, DeployViewTab } from "./lib/navigation";
import { usePaginatedQuery } from "./lib/usePaginatedQuery";
import { useScopedQuery } from "./lib/useScopedQuery";
import { useUxMode } from "./lib/uxMode";
import "./styles/deploy.css";
import type {
  EnvironmentListView,
  ReleasePage,
  ReleaseSummaryItem,
  TargetListItemView,
  TargetListView,
} from "./types";
import type { Hub } from "./useHub";

const RemoteTargetsPanel = lazy(() => import("./RemoteTargetsPanel").then(m => ({ default: m.RemoteTargetsPanel })));

interface EnvTodoBadge {
  label: string;
  tone: "danger" | "warn" | "info";
}

function resolveReleaseTitle(rel: ReleaseSummaryItem): string {
  const seq = rel.sequence_number != null ? `#${rel.sequence_number}` : "";
  const shortCommit = rel.commit_sha ? rel.commit_sha.slice(0, 8) : "";
  const srcRev = rel.source_revision_id ?? "";
  const fallback = !rel.task_id
    ? `源码提交 ${shortCommit || (srcRev ? shortenId(srcRev, 10) : shortenId(rel.object_id, 12, 6))}`
    : shortenId(rel.object_id, 12, 6);
  const title = rel.task_title || fallback;
  return seq ? `${seq} ${title}` : title;
}

function isReleaseDeployable(rel: ReleaseSummaryItem): boolean {
  return rel.valid !== false && !rel.revoked_at;
}

function isSummaryCollapsible(summary: string): boolean {
  return summary.length > 72 || summary.includes("\n");
}

export function DeployHubPanel({
  hub,
  nav,
  tab = "environments",
  onTabChange,
  jumpTarget,
  onBindEnvironment,
  onDeployOther,
  onConfigureEnvironment,
  onCreateRelease,
}: {
  hub: Hub;
  nav: AppNavigation;
  tab?: DeployViewTab;
  onTabChange?: (tab: DeployViewTab) => void;
  jumpTarget?: DeployJumpTarget | null;
  onBindEnvironment: (target?: Pick<TargetListItemView, "target_id" | "installation_id">) => void;
  onDeployOther: (bindingId?: string, releaseId?: string) => void;
  onConfigureEnvironment?: (bindingId: string, releaseId?: string) => void;
  onCreateRelease?: () => void;
}) {
  useRegisterFlowRuntime(hub, nav);
  const overview = hub.overview;
  const { isExpert } = useUxMode();
  const [localTab, setLocalTab] = useState<DeployViewTab>(tab);
  const activeTab = onTabChange ? tab : localTab;
  const setActiveTab = onTabChange ?? setLocalTab;
  const [bootstrapOpen, setBootstrapOpen] = useState(false);
  const [quickFlow, setQuickFlow] = useState<QuickFlowKind | null>(null);
  const [selectedBindingId, setSelectedBindingId] = useState("");
  const [onlyPending, setOnlyPending] = useState(false);
  const [search, setSearch] = useState("");
  const [releaseSearch, setReleaseSearch] = useState("");
  const [expandedSummaries, setExpandedSummaries] = useState<Record<string, boolean>>({});
  const envRowRefs = useRef<Map<string, HTMLButtonElement>>(new Map());

  const projectId = overview?.project.project_id ?? "";
  const canRead = hub.availableActions.includes("resource.read");
  const projectBase = projectId ? `/api/projects/${encodeURIComponent(projectId)}` : "";

  const targetsQuery = useScopedQuery<TargetListView>({
    hub,
    route: projectBase ? `${projectBase}/targets` : undefined,
    enabled: Boolean(projectBase && canRead),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0targets`,
    deps: [hub.domainRevs.environments, hub.domainRevs.deployments],
  });
  const envDetailsQuery = useScopedQuery<EnvironmentListView>({
    hub,
    route: projectBase ? `${projectBase}/environments` : undefined,
    enabled: Boolean(projectBase && canRead),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0environments`,
    deps: [hub.domainRevs.environments, hub.domainRevs.deployments],
  });
  const releasesQuery = usePaginatedQuery<ReleaseSummaryItem, ReleasePage>({
    hub,
    path: projectBase ? `${projectBase}/releases` : "",
    limit: 20,
    enabled: Boolean(projectBase && canRead),
    refreshKey: hub.domainRevs.releases,
    getId: item => item.object_id,
    deletedIds: hub.deletedIdsOf("release"),
  });

  const targets = targetsQuery.data?.items ?? [];
  const envDetails = envDetailsQuery.data?.items ?? [];
  const releaseItems = releasesQuery.items;
  const totalReleases = releasesQuery.totalCount ?? overview?.counts.releases_total ?? releaseItems.length;
  const isBusyLoading = targetsQuery.loading || releasesQuery.loading || targetsQuery.refreshing
    || releasesQuery.refreshing || envDetailsQuery.refreshing;

  const reloadAll = () => {
    targetsQuery.reload();
    envDetailsQuery.reload();
    releasesQuery.refresh();
  };

  const environments = hub.environments;
  const envDetailMap = useMemo(
    () => new Map(envDetails.map(item => [item.object_id, item])),
    [envDetails],
  );
  const releaseMap = useMemo(
    () => new Map(releaseItems.map(item => [item.object_id, item])),
    [releaseItems],
  );

  const pendingApprovals = hub.inbox?.pending_approvals ?? [];
  const configNeeded = hub.inbox?.config_needed ?? [];

  const envRows = useMemo(() => environments.map(envRef => {
    const detail = envDetailMap.get(envRef.binding_id);
    const target = targets.find(t => t.target_id === (detail?.value.target_id ?? envRef.target_id));
    const approval = pendingApprovals.find(a => a.binding_id === envRef.binding_id);
    const config = configNeeded.find(c => c.binding_id === envRef.binding_id);
    const isActiveOp = Boolean(detail?.active_operation_id || envRef.active_operation_id);
    const name = detail?.value.environment_id ?? envRef.environment_id ?? shortenId(envRef.binding_id, 14, 4);
    const targetName = detail?.value.target_id ?? envRef.target_id ?? "未绑定节点";
    const obsStatus = detail?.observation_status ?? envRef.observation_status;
    const online = target ? target.heartbeat_status === "online" : obsStatus === "current";
    const versionStatus = detail?.runtime?.version_status ?? envRef.version_status;
    const todos: EnvTodoBadge[] = [];
    if (approval) todos.push({ label: "待批准", tone: "warn" });
    if (config) todos.push({ label: "缺配置", tone: "danger" });
    if (obsStatus === "executor_takeover_pending") {
      todos.push({ label: "待新执行器采集", tone: "warn" });
    } else if (versionStatus === "mixed") {
      todos.push({ label: "混合版本", tone: "warn" });
    }
    if (isActiveOp) todos.push({ label: "部署中", tone: "info" });
    const needsAction = Boolean(approval || config || versionStatus === "mixed" || obsStatus === "executor_takeover_pending");
    const runtime = detail?.runtime;
    const liveReleaseId = runtime
      ? (runtime.version_status === "mixed" ? null : (runtime.confirmed_release_id ?? runtime.effective_release_id ?? null))
      : (detail?.observation?.state?.release_id ?? envRef.live_release_id ?? null);
    const liveRelease = liveReleaseId ? releaseMap.get(liveReleaseId) : undefined;
    const envRevision = detail?.environment_revision ?? envRef.revision ?? 0;
    const configRevision = detail?.config_revision ?? runtime?.adopted_config_revision ?? 0;
    const hasDeployed = Boolean(
      liveReleaseId
      || versionStatus === "confirmed"
      || versionStatus === "mixed"
      || envRevision > 0,
    );

    const liveReleaseSummary = versionStatus === "mixed"
      ? `混合版本${runtime ? `（${Object.keys(runtime.services ?? {}).length} 个服务）` : ""}`
      : versionStatus === "unknown"
        ? "版本待核实"
        : liveRelease
          ? resolveReleaseTitle(liveRelease)
          : liveReleaseId
            ? shortenId(liveReleaseId, 12, 4)
            : configRevision > 0
              ? `已保存配置 配置 v${configRevision}`
              : "等待首次部署";

    const revisionTag = hasDeployed ? `r${envRevision}` : "";

    return {
      envRef,
      detail,
      target,
      approval,
      config,
      todos,
      name,
      targetName,
      online,
      needsAction,
      liveReleaseSummary,
      revisionTag,
    };
  }), [environments, envDetailMap, targets, pendingApprovals, configNeeded, releaseMap]);

  const pendingEnvCount = useMemo(() => envRows.filter(r => r.needsAction).length, [envRows]);

  const filteredRows = useMemo(() => {
    const q = search.trim().toLowerCase();
    return envRows.filter(row => {
      if (onlyPending && !row.needsAction) return false;
      if (!q) return true;
      return `${row.name} ${row.targetName} ${row.envRef.binding_id} ${row.liveReleaseSummary}`.toLowerCase().includes(q);
    });
  }, [envRows, onlyPending, search]);

  useEffect(() => {
    if (!jumpTarget) return;
    if (jumpTarget.tab) setActiveTab(jumpTarget.tab);
    if (jumpTarget.bindingId && environments.some(e => e.binding_id === jumpTarget.bindingId)) {
      setSelectedBindingId(jumpTarget.bindingId);
      setOnlyPending(false);
      setSearch("");
    }
  }, [jumpTarget?.bindingId, jumpTarget?.tab, jumpTarget?.nonce, environments]);

  const selectedRow = envRows.find(r => r.envRef.binding_id === selectedBindingId)
    ?? filteredRows[0]
    ?? envRows[0];

  const focusAndSelectEnv = (index: number) => {
    const target = filteredRows[index];
    if (!target) return;
    setSelectedBindingId(target.envRef.binding_id);
    const btn = envRowRefs.current.get(target.envRef.binding_id);
    btn?.focus({ preventScroll: true });
    btn?.scrollIntoView({ block: "nearest" });
  };

  const handleEnvSearchKeyDown = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing || e.key !== "ArrowDown" || filteredRows.length === 0) return;
    e.preventDefault();
    const currentIdx = search.trim()
      ? -1
      : filteredRows.findIndex(r => r.envRef.binding_id === selectedRow?.envRef.binding_id);
    focusAndSelectEnv(currentIdx >= 0 ? currentIdx : 0);
  };

  const handleEnvRowKeyDown = (e: ReactKeyboardEvent<HTMLButtonElement>, index: number) => {
    if (filteredRows.length === 0) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      focusAndSelectEnv(Math.min(filteredRows.length - 1, index + 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      focusAndSelectEnv(Math.max(0, index - 1));
    } else if (e.key === "Home") {
      e.preventDefault();
      focusAndSelectEnv(0);
    } else if (e.key === "End") {
      e.preventDefault();
      focusAndSelectEnv(filteredRows.length - 1);
    }
  };

  const latestReleaseId = releaseItems.find(isReleaseDeployable)?.object_id ?? releaseItems[0]?.object_id;
  const filteredReleases = useMemo(() => {
    const q = releaseSearch.trim().toLowerCase();
    if (!q) return releaseItems;
    return releaseItems.filter(rel => {
      const displayTitle = resolveReleaseTitle(rel);
      return `${displayTitle} ${rel.change_summary ?? ""} ${rel.object_id} ${rel.source_revision_id ?? ""} ${rel.commit_sha ?? ""}`
        .toLowerCase()
        .includes(q);
    });
  }, [releaseItems, releaseSearch]);

  if (!overview) return null;

  const onlineTargets = targets.filter(t => t.heartbeat_status === "online").length;
  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");

  return (
    <div className="ch-deploy-shell">
      <div className="ch-subpage-bar ch-row-between ch-row-wrap">
        <div className="ch-row ch-gap-xs" role="tablist" aria-label="发布与环境分区">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "environments"}
            className={`ch-subpage-tab ${activeTab === "environments" ? "active" : ""}`}
            onClick={() => setActiveTab("environments")}
          >
            <IconRocket size={13} />
            <span>发布环境</span>
            <span className="ch-subpage-count">{environments.length}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "releases"}
            className={`ch-subpage-tab ${activeTab === "releases" ? "active" : ""}`}
            onClick={() => setActiveTab("releases")}
          >
            <IconPackage size={13} />
            <span>版本库</span>
            <span className="ch-subpage-count">{totalReleases}</span>
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "targets"}
            className={`ch-subpage-tab ${activeTab === "targets" ? "active" : ""}`}
            onClick={() => setActiveTab("targets")}
          >
            <IconServer size={13} />
            <span>服务器节点</span>
            <span className="ch-subpage-count">{onlineTargets}/{targets.length}</span>
          </button>
        </div>

        <div className="ch-btn-group">
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-icon"
            title="刷新状态"
            aria-label="刷新状态"
            disabled={isBusyLoading}
            onClick={() => { reloadAll(); void hub.refresh(); }}
          >
            <IconRefresh size={13} />
          </button>
          <ActionButton
            size="sm"
            disabled={!canManage}
            disabledReason={manageDisabledReason}
            onClick={() => setBootstrapOpen(true)}
          >
            <IconServer size={12} />
            <span>接入新节点</span>
          </ActionButton>
          <ActionButton
            size="sm"
            variant="primary"
            disabled={!canManage}
            disabledReason={manageDisabledReason}
            onClick={() => onBindEnvironment()}
          >
            <IconPlus size={12} />
            <span>绑定新环境</span>
          </ActionButton>
        </div>
      </div>

      {(targetsQuery.error || targetsQuery.refreshError || envDetailsQuery.refreshError || releasesQuery.error) && (
        <div className="ch-stack-sm ch-mt-sm ch-flex-none" style={{ padding: "0 var(--space-4)" }}>
          {targetsQuery.error && (
            <ErrorNotice
              code={targetsQuery.error}
              prefix="读取远端节点状态失败"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={targetsQuery.reload}>重试</button>}
            />
          )}
          {targetsQuery.refreshError && (
            <ErrorNotice
              tone="warn"
              code={targetsQuery.refreshError}
              prefix="后台刷新远端节点状态失败（仍显示上次结果）"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={targetsQuery.reload}>重试</button>}
            />
          )}
          {envDetailsQuery.refreshError && (
            <ErrorNotice
              tone="warn"
              code={envDetailsQuery.refreshError}
              prefix="后台刷新环境详情失败（仍显示上次结果）"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={envDetailsQuery.reload}>重试</button>}
            />
          )}
          {releasesQuery.error && (
            <ErrorNotice
              code={releasesQuery.error}
              prefix="读取已打包版本失败"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={releasesQuery.refresh}>重试</button>}
            />
          )}
        </div>
      )}

      {activeTab === "targets" ? (
        <Suspense fallback={<div className="ch-single-pane"><EmptyState title="正在加载服务器节点…" /></div>}>
          <RemoteTargetsPanel
            hub={hub}
            nav={nav}
            onCreateEnvForTarget={target => onBindEnvironment(target)}
          />
        </Suspense>
      ) : activeTab === "releases" ? (
        <div className="ch-single-pane">
          <div className="ch-section-head ch-row-wrap">
            <div>
              <h1 className="ch-list-title">版本库</h1>
              <p className="ch-muted">
                已加载 {releaseItems.length} / 共 {totalReleases} 个已打包版本
              </p>
            </div>
            <div className="ch-btn-group">
              <div className="ch-search-box">
                <IconSearch size={13} />
                <input
                  className="ch-search-input"
                  value={releaseSearch}
                  onChange={e => setReleaseSearch(e.target.value)}
                  placeholder="筛选已加载版本的标题或提交…"
                />
              </div>
              <ActionButton
                size="sm"
                disabled={!canManage}
                disabledReason={manageDisabledReason}
                onClick={() => setQuickFlow("test_only")}
              >
                <IconFileCheck size={12} />
                <span>只测试代码</span>
              </ActionButton>
              <ActionButton
                variant="primary"
                size="sm"
                disabled={!canManage}
                disabledReason={manageDisabledReason}
                onClick={() => setQuickFlow("release_only")}
              >
                <IconRocket size={12} />
                <span>直接发布</span>
              </ActionButton>
              {onCreateRelease && (
                <ActionButton
                  size="sm"
                  disabled={!canManage}
                  disabledReason={manageDisabledReason}
                  onClick={onCreateRelease}
                >
                  <IconPlus size={12} />
                  <span>验证并打包版本</span>
                </ActionButton>
              )}
            </div>
          </div>

          {releasesQuery.loading && releaseItems.length === 0 ? (
            <EmptyState icon={<IconPackage size={20} />} title="正在加载版本列表…" />
          ) : filteredReleases.length === 0 ? (
            <EmptyState
              icon={<IconPackage size={20} />}
              title={totalReleases === 0 ? "还没有已打包版本" : "没有匹配的版本"}
              description={totalReleases === 0 ? "研发任务通过验收并合入后会自动打包生成版本，也可以直接从代码提交发起发布或手动打包。" : undefined}
              action={totalReleases === 0 ? (
                <div className="ch-btn-group">
                  <ActionButton
                    variant="primary"
                    size="sm"
                    disabled={!canManage}
                    disabledReason={manageDisabledReason}
                    onClick={() => setQuickFlow("release_only")}
                  >
                    <IconRocket size={12} />
                    <span>直接发布</span>
                  </ActionButton>
                  {onCreateRelease && (
                    <ActionButton
                      size="sm"
                      disabled={!canManage}
                      disabledReason={manageDisabledReason}
                      onClick={onCreateRelease}
                    >
                      <IconPlus size={12} />
                      <span>验证并打包版本</span>
                    </ActionButton>
                  )}
                </div>
              ) : undefined}
            />
          ) : (
            <div className="ch-form-stack">
              <div className="ch-table-wrap">
                <table className="ch-table">
                  <thead>
                    <tr>
                      <th>版本与交付说明</th>
                      <th>来源与提交</th>
                      <th>状态</th>
                      <th>打包时间</th>
                      <th className="num">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredReleases.map(rel => {
                      const heading = resolveReleaseTitle(rel);
                      const shortCommit = rel.commit_sha ? rel.commit_sha.slice(0, 8) : "";
                      const sourceKind = rel.source_kind ?? (rel.task_id ? "task_merge" : "source_revision");
                      const deliveryId = rel.latest_delivery_id || rel.delivery_id || null;
                      const revoked = Boolean(rel.revoked_at);
                      const invalid = rel.valid === false;
                      const invalidReasons = rel.invalid_reasons ?? [];
                      const summaryExpanded = Boolean(expandedSummaries[rel.object_id]);
                      const canToggleSummary = Boolean(rel.change_summary && isSummaryCollapsible(rel.change_summary));
                      const deployBlockedReason = !canManage
                        ? manageDisabledReason
                        : revoked
                          ? `该版本已撤销${rel.revoked_reason ? `（${rel.revoked_reason}）` : ""}，无法部署`
                          : invalid
                            ? `该版本已失效${invalidReasons.length ? `（${invalidReasons.join("、")}）` : ""}，无法部署`
                            : undefined;

                      return (
                        <tr key={rel.object_id}>
                          <td>
                            <div className="ch-stack-xs">
                              <div className="ch-row ch-row-wrap">
                                <button
                                  type="button"
                                  className="ch-release-btn"
                                  onClick={() => nav.openRelease(rel.object_id)}
                                >
                                  <span className="ch-release-main">{heading}</span>
                                </button>
                                <span className="ch-code-tag">
                                  {sourceKind === "source_revision" ? "源码提交" : "开发任务"}
                                </span>
                                {rel.created_at && (
                                  <span className="ch-muted">
                                    · <TimeText value={rel.created_at} relativeOnly />
                                  </span>
                                )}
                              </div>
                              {rel.change_summary && (
                                <div className="ch-stack-xs">
                                  <div
                                    className={`ch-muted ch-summary-clamp${summaryExpanded ? " expanded" : ""}`}
                                    data-expanded={summaryExpanded ? "true" : "false"}
                                  >
                                    {rel.change_summary}
                                  </div>
                                  {canToggleSummary && (
                                    <div>
                                      <button
                                        type="button"
                                        className="ch-btn ch-btn-xs ch-btn-ghost"
                                        onClick={() => setExpandedSummaries(prev => ({
                                          ...prev,
                                          [rel.object_id]: !prev[rel.object_id],
                                        }))}
                                      >
                                        {summaryExpanded ? "收起说明" : "展开完整说明"}
                                      </button>
                                    </div>
                                  )}
                                </div>
                              )}
                            </div>
                          </td>
                          <td>
                            <div className="ch-row ch-row-wrap">
                              {shortCommit && <span className="ch-code-inline">{shortCommit}</span>}
                              {!isExpert && rel.service_names.length > 0 && (
                                <span className="ch-muted">{rel.service_names.join("、")}</span>
                              )}
                              {isExpert && rel.source_revision_id && (
                                <IdChip value={rel.source_revision_id} label="源码" />
                              )}
                              {isExpert && (
                                <IdChip value={rel.object_id} onClick={() => nav.openRelease(rel.object_id)} />
                              )}
                              {isExpert && deliveryId && (
                                <IdChip value={deliveryId} label="交付" onClick={() => nav.openDelivery(deliveryId)} />
                              )}
                            </div>
                          </td>
                          <td>
                            <div className="ch-stack-xs">
                              {revoked ? (
                                <StatusBadge value="revoked" label="已撤销" />
                              ) : invalid ? (
                                <StatusBadge value="invalid" label="已失效" />
                              ) : (
                                <StatusBadge value="valid" label="有效" />
                              )}
                              {(rel.revoked_reason || invalidReasons.length > 0) && (
                                <span className="ch-field-hint">
                                  {rel.revoked_reason || invalidReasons.join("、")}
                                </span>
                              )}
                            </div>
                          </td>
                          <td><TimeText value={rel.created_at} fallback="—" /></td>
                          <td className="num">
                            <div className="ch-row-end ch-row-wrap">
                              {deliveryId && (
                                <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDelivery(deliveryId)}>
                                  交付进度
                                </button>
                              )}
                              <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openRelease(rel.object_id)}>
                                查看详情
                              </button>
                              {environments.length > 0 && (
                                <ActionButton
                                  size="sm"
                                  variant="primary"
                                  disabled={Boolean(deployBlockedReason)}
                                  disabledReason={deployBlockedReason}
                                  onClick={() => onDeployOther(selectedRow?.envRef.binding_id, rel.object_id)}
                                >
                                  部署
                                </ActionButton>
                              )}
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              {releasesQuery.nextCursor && (
                <div className="ch-row-end">
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    disabled={releasesQuery.loadingMore}
                    onClick={() => { void releasesQuery.loadMore(); }}
                  >
                    {releasesQuery.loadingMore ? "加载中…" : `加载更多版本（已显示 ${releaseItems.length} / ${totalReleases}）`}
                  </button>
                </div>
              )}
            </div>
          )}
        </div>
      ) : environments.length === 0 ? (
        <div className="ch-single-pane">
          <div className="ch-card">
            <EmptyState
              icon={<IconServer size={22} />}
              title="还没有绑定发布环境"
              description={
                targets.length === 0
                  ? "先点「接入新节点」装好 Remote Agent，再点「绑定新环境」创建发布目标。"
                  : `已接入 ${targets.length} 台节点，点击「绑定新环境」就能开始部署。`
              }
              action={
                <div className="ch-btn-group">
                  {targets.length === 0 && (
                    <ActionButton
                      variant="primary"
                      disabled={!canManage}
                      disabledReason={manageDisabledReason}
                      onClick={() => setBootstrapOpen(true)}
                    >
                      <IconServer size={13} />
                      <span>接入新节点</span>
                    </ActionButton>
                  )}
                  <ActionButton
                    variant={targets.length > 0 ? "primary" : "default"}
                    disabled={!canManage}
                    disabledReason={manageDisabledReason}
                    onClick={() => onBindEnvironment()}
                  >
                    <IconPlus size={13} />
                    <span>绑定新环境</span>
                  </ActionButton>
                </div>
              }
            />
          </div>
        </div>
      ) : (
        <div className="ch-split">
          <ResizablePane
            as="aside"
            className="ch-env-list-pane"
            ariaLabel="环境清单"
            storageKey="cloudhelm-width-env-list"
            defaultWidth={300}
            minWidth={230}
            maxWidth={460}
          >
            <div className="ch-list-header">
              <div className="ch-list-title-row">
                <h1 className="ch-list-title">发布环境</h1>
                <span className="ch-list-count">{filteredRows.length}/{environments.length}</span>
              </div>
              <div className="ch-search-box">
                <IconSearch size={13} />
                <input
                  className="ch-search-input"
                  aria-label="搜索环境"
                  value={search}
                  onChange={e => setSearch(e.target.value)}
                  onKeyDown={handleEnvSearchKeyDown}
                  placeholder="搜索环境或节点…"
                />
              </div>
              <div className="ch-filter-chips">
                <button
                  type="button"
                  className={`ch-filter-chip ${!onlyPending ? "active" : ""}`}
                  onClick={() => setOnlyPending(false)}
                >
                  全部 ({environments.length})
                </button>
                <button
                  type="button"
                  className={`ch-filter-chip ${onlyPending ? "active" : ""}`}
                  onClick={() => setOnlyPending(true)}
                >
                  待处理 ({pendingEnvCount})
                </button>
              </div>
            </div>

            <div className="ch-list-scroll">
              {filteredRows.length === 0 ? (
                <EmptyState title="没有匹配的环境" description={onlyPending ? "目前没有待处理环境。" : undefined} />
              ) : filteredRows.map((row, idx) => {
                const selected = selectedRow?.envRef.binding_id === row.envRef.binding_id;
                const primaryTodo = row.todos[0];
                const extraCount = row.todos.length > 1 ? row.todos.length - 1 : 0;
                const todoTooltip = row.todos.map(t => t.label).join(" · ");

                return (
                  <button
                    ref={el => {
                      if (el) envRowRefs.current.set(row.envRef.binding_id, el);
                      else envRowRefs.current.delete(row.envRef.binding_id);
                    }}
                    key={row.envRef.binding_id}
                    type="button"
                    className={`ch-list-row ${selected ? "selected" : ""}`}
                    aria-pressed={selected}
                    onClick={() => setSelectedBindingId(row.envRef.binding_id)}
                    onKeyDown={e => handleEnvRowKeyDown(e, idx)}
                  >
                    <div className="ch-row-top">
                      <span className="ch-row-heading" title={`${row.name} · ${row.targetName}`}>
                        <span
                          className={`ch-env-dot ${row.online ? "online" : ""}`}
                          title={row.online ? "节点在线" : "节点离线或等待上报"}
                        />
                        <span className="ch-row-title">{row.name}</span>
                        <span className="ch-row-target">· {row.targetName}</span>
                      </span>
                      {primaryTodo && (
                        <span className="ch-badge-cluster" title={`全部待办状态：${todoTooltip}`}>
                          <span className={`ch-status ${primaryTodo.tone}`}>
                            {primaryTodo.label}
                          </span>
                          {extraCount > 0 && (
                            <span className="ch-extra-pill" aria-label={`另有 ${extraCount} 项待办状态：${todoTooltip}`}>
                              +{extraCount}
                            </span>
                          )}
                        </span>
                      )}
                    </div>
                    <div className="ch-row-meta ch-env-row-meta">
                      <span className="ch-row-sub ch-truncate ch-flex-1" title={row.liveReleaseSummary}>{row.liveReleaseSummary}</span>
                      {isExpert && row.revisionTag && (
                        <span className="ch-mono ch-flex-none ch-env-row-rev">{row.revisionTag}</span>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          </ResizablePane>

          {selectedRow && (
            <EnvironmentDeployCard
              key={selectedRow.envRef.binding_id}
              hub={hub}
              projectId={projectId}
              envRef={selectedRow.envRef}
              initialEnvDetail={selectedRow.detail}
              target={selectedRow.target}
              releaseItems={releaseItems}
              latestReleaseId={latestReleaseId}
              inboxApproval={selectedRow.approval}
              inboxConfig={selectedRow.config}
              nav={nav}
              onDeployOther={bid => onDeployOther(bid)}
              onConfigureEnvironment={onConfigureEnvironment}
            />
          )}
        </div>
      )}

      {bootstrapOpen && (
        <RemoteSshBootstrapModal
          hub={hub}
          projectId={projectId}
          onBootstrapped={() => {
            reloadAll();
            void hub.refreshStackHealth();
          }}
          close={() => setBootstrapOpen(false)}
        />
      )}

      <QuickFlowModal
        open={quickFlow !== null}
        kind={quickFlow ?? "release_only"}
        hub={hub}
        nav={nav}
        onClose={() => setQuickFlow(null)}
      />
    </div>
  );
}
