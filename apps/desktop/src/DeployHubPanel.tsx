import { lazy, Suspense, useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from "react";
import { pickAttentionPlan } from "./components/DeploymentAttentionCallout";
import { EnvironmentDeployCard } from "./components/EnvironmentDeployCard";
import { IconPackage, IconPlus, IconRefresh, IconRocket, IconSearch, IconServer } from "./components/Icons";
import { ActionButton, EmptyState, ErrorNotice, IdChip, StatusBadge, TimeText } from "./components/Primitives";
import { RemoteSshBootstrapModal } from "./components/RemoteSshBootstrapModal";
import { ResizablePane } from "./components/ResizablePane";
import { shortenId } from "./lib/format";
import type { AppNavigation, DeployJumpTarget, DeployViewTab } from "./lib/navigation";
import { useScopedQuery } from "./lib/useScopedQuery";
import "./styles/deploy.css";
import type {
  EnvironmentListView, ReleaseListItem, ReleaseListView, TargetListItemView, TargetListView, Task,
} from "./types";
import type { Hub } from "./useHub";

const RemoteTargetsPanel = lazy(() => import("./RemoteTargetsPanel").then(m => ({ default: m.RemoteTargetsPanel })));

interface EnvTodoBadge {
  label: string;
  tone: "danger" | "warn" | "info";
}

function resolveReleaseTitle(rel: ReleaseListItem, taskTitleMap: Map<string, string>): string {
  const seq = rel.sequence_number != null ? `#${rel.sequence_number}` : "";
  const taskId = typeof rel.value.task_id === "string" ? rel.value.task_id : "";
  const shortCommit = typeof rel.value.source_commit === "string" ? rel.value.source_commit.slice(0, 8) : "";
  const srcRev = rel.source_revision_id ?? (typeof rel.value.source_revision_id === "string" ? rel.value.source_revision_id : "");
  const fallback = !taskId
    ? `源码提交 ${shortCommit || (srcRev ? shortenId(srcRev, 10) : shortenId(rel.object_id, 12, 6))}`
    : shortenId(rel.object_id, 12, 6);
  const title = rel.task_title || (taskId ? taskTitleMap.get(taskId) : undefined) || fallback;
  return seq ? `${seq} ${title}` : title;
}

function isReleaseDeployable(rel: ReleaseListItem): boolean {
  return rel.valid !== false && !rel.revoked_at;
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
}: {
  hub: Hub;
  nav: AppNavigation;
  tab?: DeployViewTab;
  onTabChange?: (tab: DeployViewTab) => void;
  jumpTarget?: DeployJumpTarget | null;
  onBindEnvironment: (target?: Pick<TargetListItemView, "target_id" | "installation_id">) => void;
  onDeployOther: (bindingId?: string, releaseId?: string) => void;
  onConfigureEnvironment?: (bindingId: string, releaseId?: string) => void;
}) {
  const snapshot = hub.snapshot;
  const [localTab, setLocalTab] = useState<DeployViewTab>(tab);
  const activeTab = onTabChange ? tab : localTab;
  const setActiveTab = onTabChange ?? setLocalTab;
  const [bootstrapOpen, setBootstrapOpen] = useState(false);
  const [selectedBindingId, setSelectedBindingId] = useState("");
  const [onlyPending, setOnlyPending] = useState(false);
  const [search, setSearch] = useState("");
  const [releaseSearch, setReleaseSearch] = useState("");
  const envRowRefs = useRef<Map<string, HTMLButtonElement>>(new Map());

  const projectId = snapshot?.project.project_id ?? "";
  const canRead = !!snapshot?.available_actions.includes("resource.read");
  const deliveryRev = hub.domainRevs.delivery;
  const projectBase = projectId ? `/api/projects/${encodeURIComponent(projectId)}` : "";

  const targetsQuery = useScopedQuery<TargetListView>({
    hub,
    route: projectBase ? `${projectBase}/targets` : undefined,
    enabled: Boolean(projectBase && canRead),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0targets`,
    deps: [deliveryRev],
  });
  const envDetailsQuery = useScopedQuery<EnvironmentListView>({
    hub,
    route: projectBase ? `${projectBase}/environments` : undefined,
    enabled: Boolean(projectBase && canRead),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0environments`,
    deps: [deliveryRev],
  });
  const releasesQuery = useScopedQuery<ReleaseListView>({
    hub,
    route: projectBase ? `${projectBase}/releases` : undefined,
    enabled: Boolean(projectBase && canRead),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0releases`,
    deps: [deliveryRev],
  });

  const targets = targetsQuery.data?.items ?? [];
  const envDetails = envDetailsQuery.data?.items ?? [];
  const releaseItems = releasesQuery.data?.items ?? [];
  const releasesLoaded = releasesQuery.data !== undefined;
  const isBusyLoading = targetsQuery.loading || releasesQuery.loading || targetsQuery.refreshing || releasesQuery.refreshing || envDetailsQuery.refreshing;

  const reloadAll = () => {
    targetsQuery.reload();
    envDetailsQuery.reload();
    releasesQuery.reload();
  };

  const objects = snapshot?.objects ?? [];
  const environments = useMemo(() => objects.filter(o => o.kind === "environment"), [objects]);
  const plans = useMemo(() => objects.filter(o => o.kind === "plan"), [objects]);
  const envDetailMap = useMemo(
    () => new Map(envDetails.map(item => [item.object_id, item])),
    [envDetails],
  );
  const taskTitleMap = useMemo(
    () => new Map<string, string>((hub.tasks ?? []).map((t: Task) => [t.task_id, t.declaration.title])),
    [hub.tasks],
  );
  const releaseMap = useMemo(
    () => new Map(releaseItems.map(item => [item.object_id, item])),
    [releaseItems],
  );

  const pendingApprovals = hub.inbox?.pending_approvals ?? [];
  const configNeeded = hub.inbox?.config_needed ?? [];

  const envRows = useMemo(() => environments.map(envObj => {
    const detail = envDetailMap.get(envObj.object_id);
    const target = targets.find(t => t.target_id === (detail?.value.target_id ?? envObj.target_id));
    const approval = pendingApprovals.find(a => a.binding_id === envObj.object_id);
    const config = configNeeded.find(c => c.binding_id === envObj.object_id);
    const envPlans = plans.filter(p => p.binding_id === envObj.object_id);
    const attentionPlan = pickAttentionPlan(envPlans, envObj.operation_id, envObj.revision);
    const runningPlan = envPlans.find(p =>
      p.status === "awaiting_remote_agent" || p.status === "execution_registered" || p.status === "needs_reconciliation",
    );
    const name = detail?.value.environment_id ?? envObj.environment_id ?? shortenId(envObj.object_id, 14, 4);
    const targetName = detail?.value.target_id ?? envObj.target_id ?? "未绑定节点";
    const online = target ? target.heartbeat_status === "online" : detail?.observation_status === "current";
    const todos: EnvTodoBadge[] = [];
    if (attentionPlan) todos.push({ label: "需处理", tone: "danger" });
    if (approval) todos.push({ label: "待批准", tone: "warn" });
    if (config) todos.push({ label: "缺配置", tone: "danger" });
    if (detail?.observation_status === "executor_takeover_pending") {
      todos.push({ label: "待新执行器采集", tone: "warn" });
    } else if (detail?.runtime?.version_status === "mixed") {
      todos.push({ label: "混合版本", tone: "warn" });
    }
    if (runningPlan) todos.push({ label: "部署中", tone: "info" });
    const needsAction = Boolean(approval || config || attentionPlan);
    const runtime = detail?.runtime;
    const liveReleaseId = runtime
      ? (runtime.version_status === "mixed" ? null : (runtime.confirmed_release_id ?? runtime.effective_release_id ?? null))
      : (detail?.observation?.state?.release_id ?? envObj.release_id ?? null);
    const liveRelease = liveReleaseId ? releaseMap.get(liveReleaseId) : undefined;
    const liveReleaseSummary = runtime?.version_status === "mixed"
      ? `混合版本（${Object.keys(runtime.services ?? {}).length} 个服务）`
      : runtime?.version_status === "unknown"
        ? "版本待核实"
        : liveRelease
          ? resolveReleaseTitle(liveRelease, taskTitleMap)
          : liveReleaseId
            ? shortenId(liveReleaseId, 12, 4)
            : "尚未部署";

    return {
      envObj,
      detail,
      target,
      approval,
      config,
      attentionPlan,
      runningPlan,
      todos,
      name,
      targetName,
      online,
      needsAction,
      liveReleaseSummary,
    };
  }), [environments, envDetailMap, targets, pendingApprovals, configNeeded, plans, releaseMap, taskTitleMap]);

  const pendingEnvCount = useMemo(() => envRows.filter(r => r.needsAction).length, [envRows]);

  const filteredRows = useMemo(() => {
    const q = search.trim().toLowerCase();
    return envRows.filter(row => {
      if (onlyPending && !row.needsAction) return false;
      if (!q) return true;
      return `${row.name} ${row.targetName} ${row.envObj.object_id} ${row.liveReleaseSummary}`.toLowerCase().includes(q);
    });
  }, [envRows, onlyPending, search]);

  useEffect(() => {
    if (!jumpTarget) return;
    if (jumpTarget.tab) setActiveTab(jumpTarget.tab);
    if (jumpTarget.bindingId && environments.some(e => e.object_id === jumpTarget.bindingId)) {
      setSelectedBindingId(jumpTarget.bindingId);
      setOnlyPending(false);
      setSearch("");
    }
  }, [jumpTarget?.bindingId, jumpTarget?.tab, jumpTarget?.nonce, environments]);

  const selectedRow = envRows.find(r => r.envObj.object_id === selectedBindingId)
    ?? filteredRows[0]
    ?? envRows[0];

  const focusAndSelectEnv = (index: number) => {
    const target = filteredRows[index];
    if (!target) return;
    setSelectedBindingId(target.envObj.object_id);
    const btn = envRowRefs.current.get(target.envObj.object_id);
    btn?.focus({ preventScroll: true });
    btn?.scrollIntoView({ block: "nearest" });
  };

  const handleEnvSearchKeyDown = (e: ReactKeyboardEvent<HTMLInputElement>) => {
    if (e.nativeEvent.isComposing || e.key !== "ArrowDown" || filteredRows.length === 0) return;
    e.preventDefault();
    const currentIdx = search.trim()
      ? -1
      : filteredRows.findIndex(r => r.envObj.object_id === selectedRow?.envObj.object_id);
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

  const releaseCount = releaseItems.length;
  const latestReleaseId = releaseItems.find(isReleaseDeployable)?.object_id ?? releaseItems[0]?.object_id;
  const filteredReleases = useMemo(() => {
    const q = releaseSearch.trim().toLowerCase();
    if (!q) return releaseItems;
    return releaseItems.filter(rel => {
      const displayTitle = resolveReleaseTitle(rel, taskTitleMap);
      const srcRev = rel.source_revision_id ?? (typeof rel.value.source_revision_id === "string" ? rel.value.source_revision_id : "");
      return `${displayTitle} ${rel.change_summary ?? ""} ${rel.object_id} ${srcRev} ${String(rel.value.source_commit ?? "")}`
        .toLowerCase()
        .includes(q);
    });
  }, [releaseItems, releaseSearch, taskTitleMap]);

  if (!snapshot) return null;

  const onlineTargets = targets.filter(t => t.heartbeat_status === "online").length;
  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");

  return (
    <div className="ch-deploy-shell">
      <div className="ch-subpage-bar" style={{ justifyContent: "space-between", flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 4 }} role="tablist" aria-label="发布与环境分区">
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
            <span className="ch-subpage-count">
              {!releasesLoaded && releasesQuery.loading ? "…" : releaseCount}
            </span>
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

      {targetsQuery.error && (
        <div style={{ padding: "10px 18px 0" }}>
          <ErrorNotice
            code={targetsQuery.error}
            prefix="读取远端节点状态失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={targetsQuery.reload}>重试</button>}
          />
        </div>
      )}
      {targetsQuery.refreshError && (
        <div style={{ padding: "10px 18px 0" }}>
          <ErrorNotice
            tone="warn"
            code={targetsQuery.refreshError}
            prefix="后台刷新远端节点状态失败（仍显示上次结果）"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={targetsQuery.reload}>重试</button>}
          />
        </div>
      )}
      {envDetailsQuery.refreshError && (
        <div style={{ padding: "10px 18px 0" }}>
          <ErrorNotice
            tone="warn"
            code={envDetailsQuery.refreshError}
            prefix="后台刷新环境详情失败（仍显示上次结果）"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={envDetailsQuery.reload}>重试</button>}
          />
        </div>
      )}
      {releasesQuery.error && (
        <div style={{ padding: "10px 18px 0" }}>
          <ErrorNotice
            code={releasesQuery.error}
            prefix="读取已打包版本失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={releasesQuery.reload}>重试</button>}
          />
        </div>
      )}
      {releasesQuery.refreshError && (
        <div style={{ padding: "10px 18px 0" }}>
          <ErrorNotice
            tone="warn"
            code={releasesQuery.refreshError}
            prefix="后台刷新已打包版本失败（仍显示上次结果）"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={releasesQuery.reload}>重试</button>}
          />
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
          <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
            <div>
              <h1 className="ch-list-title" style={{ fontSize: 16 }}>版本库</h1>
              <p className="ch-muted" style={{ margin: "2px 0 0" }}>共 {releaseCount} 个已打包版本</p>
            </div>
            <div className="ch-search-box" style={{ width: 260 }}>
              <IconSearch size={13} />
              <input
                className="ch-search-input"
                value={releaseSearch}
                onChange={e => setReleaseSearch(e.target.value)}
                placeholder="搜索序号、需求标题或提交…"
              />
            </div>
          </div>
          {filteredReleases.length === 0 ? (
            <EmptyState
              icon={<IconPackage size={20} />}
              title={releaseCount === 0 ? "还没有已打包版本" : "没有匹配的版本"}
              description={releaseCount === 0 ? "研发任务通过验收并合入后会自动打包生成版本。" : undefined}
            />
          ) : (
            <div className="ch-card" style={{ padding: 0, overflow: "hidden" }}>
              <div className="ch-table-wrap">
                <table className="ch-table">
                  <thead>
                    <tr>
                      <th>版本</th>
                      <th>来源与提交</th>
                      <th>状态</th>
                      <th>打包时间</th>
                      <th style={{ textAlign: "right" }}>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredReleases.map(rel => {
                      const heading = resolveReleaseTitle(rel, taskTitleMap);
                      const shortCommit = typeof rel.value.source_commit === "string"
                        ? rel.value.source_commit.slice(0, 8)
                        : "";
                      const sourceKind = rel.source_kind ?? rel.value.source_kind ?? (rel.value.task_id ? "task_merge" : "source_revision");
                      const sourceRevId = rel.source_revision_id ?? (typeof rel.value.source_revision_id === "string" ? rel.value.source_revision_id : "");
                      const revoked = Boolean(rel.revoked_at);
                      const invalid = rel.valid === false;
                      const invalidReasons = rel.invalid_reasons ?? [];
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
                            <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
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
                                  <span className="ch-muted" style={{ fontSize: 12 }}>
                                    · <TimeText value={rel.created_at} relativeOnly />
                                  </span>
                                )}
                              </div>
                              {rel.change_summary && (
                                <span className="ch-muted" style={{ fontSize: 12 }}>{rel.change_summary}</span>
                              )}
                            </div>
                          </td>
                          <td>
                            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                              {shortCommit && <span className="ch-code-inline">{shortCommit}</span>}
                              {sourceRevId && <IdChip value={sourceRevId} label="源码" />}
                              <IdChip value={rel.object_id} onClick={() => nav.openRelease(rel.object_id)} />
                            </div>
                          </td>
                          <td>
                            <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                              {revoked ? (
                                <StatusBadge value="revoked" label="已撤销" />
                              ) : invalid ? (
                                <StatusBadge value="invalid" label="已失效" />
                              ) : (
                                <StatusBadge value="valid" label="有效" />
                              )}
                              {(rel.revoked_reason || invalidReasons.length > 0) && (
                                <span className="ch-muted" style={{ fontSize: 11 }}>
                                  {rel.revoked_reason || invalidReasons.join("、")}
                                </span>
                              )}
                            </div>
                          </td>
                          <td><TimeText value={rel.created_at} fallback="—" /></td>
                          <td style={{ textAlign: "right" }}>
                            <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
                              <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openRelease(rel.object_id)}>
                                查看详情
                              </button>
                              {environments.length > 0 && (
                                <ActionButton
                                  size="sm"
                                  variant="primary"
                                  disabled={Boolean(deployBlockedReason)}
                                  disabledReason={deployBlockedReason}
                                  onClick={() => onDeployOther(selectedRow?.envObj.object_id, rel.object_id)}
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
                  只看待处理 ({pendingEnvCount})
                </button>
              </div>
            </div>

            <div className="ch-list-scroll">
              {filteredRows.length === 0 ? (
                <EmptyState title="没有匹配的环境" description={onlyPending ? "目前没有待处理环境。" : undefined} />
              ) : filteredRows.map((row, idx) => {
                const selected = selectedRow?.envObj.object_id === row.envObj.object_id;
                const primaryTodo = row.todos[0];
                const extraCount = row.todos.length > 1 ? row.todos.length - 1 : 0;
                const todoTooltip = row.todos.map(t => t.label).join(" · ");

                return (
                  <button
                    ref={el => {
                      if (el) envRowRefs.current.set(row.envObj.object_id, el);
                      else envRowRefs.current.delete(row.envObj.object_id);
                    }}
                    key={row.envObj.object_id}
                    type="button"
                    className={`ch-list-row ${selected ? "selected" : ""}`}
                    aria-pressed={selected}
                    onClick={() => setSelectedBindingId(row.envObj.object_id)}
                    onKeyDown={e => handleEnvRowKeyDown(e, idx)}
                  >
                    <div className="ch-row-top">
                      <span
                        className="ch-row-heading"
                        title={`${row.name} · ${row.targetName}`}
                      >
                        <span
                          className={`ch-env-dot ${row.online ? "online" : ""}`}
                          title={row.online ? "节点在线" : "节点离线或等待上报"}
                          style={{ alignSelf: "center" }}
                        />
                        <span className="ch-row-title">{row.name}</span>
                        <span className="ch-row-target">· {row.targetName}</span>
                      </span>
                      {primaryTodo && (
                        <span className="ch-badge-cluster" title={`全部待办状态：${todoTooltip}`}>
                          <span className={`ch-status ${primaryTodo.tone}`} style={{ height: 19, padding: "0 6px" }}>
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
                    <div className="ch-row-meta">
                      <span className="ch-row-sub" title={row.liveReleaseSummary}>{row.liveReleaseSummary}</span>
                      <span className="ch-mono">r{row.envObj.revision}</span>
                    </div>
                  </button>
                );
              })}
            </div>
          </ResizablePane>

          {selectedRow && (
            <EnvironmentDeployCard
              key={selectedRow.envObj.object_id}
              hub={hub}
              projectId={projectId}
              envObj={selectedRow.envObj}
              initialEnvDetail={selectedRow.detail}
              target={selectedRow.target}
              plans={plans}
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
    </div>
  );
}
