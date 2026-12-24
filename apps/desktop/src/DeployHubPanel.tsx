import { useEffect, useMemo, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { pickAttentionPlan } from "./components/DeploymentAttentionCallout";
import { EnvironmentDeployCard } from "./components/EnvironmentDeployCard";
import { IconPackage, IconPlus, IconRefresh, IconSearch, IconServer } from "./components/Icons";
import { ActionButton, EmptyState, ErrorNotice } from "./components/Primitives";
import { RemoteSshBootstrapModal } from "./components/RemoteSshBootstrapModal";
import { shortenId } from "./lib/format";
import type { AppNavigation, DeployJumpTarget } from "./lib/navigation";
import type {
  EnvironmentListView, EnvironmentView, ReleaseListItem, ReleaseListView, TargetListItemView, TargetListView,
} from "./types";
import type { Hub } from "./useHub";

export function DeployHubPanel({
  hub,
  nav,
  jumpTarget,
  onBindEnvironment,
  onDeployOther,
}: {
  hub: Hub;
  nav: AppNavigation;
  jumpTarget?: DeployJumpTarget | null;
  onBindEnvironment: () => void;
  onDeployOther: (bindingId?: string) => void;
}) {
  const snapshot = hub.snapshot;
  const [targets, setTargets] = useState<TargetListItemView[]>([]);
  const [envDetails, setEnvDetails] = useState<EnvironmentView[]>([]);
  const [targetError, setTargetError] = useState("");
  const [loadingTargets, setLoadingTargets] = useState(false);
  const [releaseItems, setReleaseItems] = useState<ReleaseListItem[]>([]);
  const [releasesLoaded, setReleasesLoaded] = useState(false);
  const [loadingReleases, setLoadingReleases] = useState(false);
  const [releasesError, setReleasesError] = useState("");
  const [bootstrapOpen, setBootstrapOpen] = useState(false);
  const [reload, setReload] = useState(0);
  const [selectedBindingId, setSelectedBindingId] = useState("");
  const [onlyPending, setOnlyPending] = useState(false);
  const [search, setSearch] = useState("");

  const projectId = snapshot?.project.project_id ?? "";
  const canRead = !!snapshot?.available_actions.includes("resource.read");

  useEffect(() => {
    setReleaseItems([]);
    setReleasesLoaded(false);
    setReleasesError("");
  }, [projectId]);

  useEffect(() => {
    if (!projectId || !hub.generation || !canRead) return;
    let active = true;
    setLoadingTargets(true);
    setTargetError("");
    void hub.query<TargetListView>(`/api/projects/${encodeURIComponent(projectId)}/targets`, () => active)
      .then(data => { if (active) setTargets(data.items); })
      .catch(reason => { if (!sessionChanged(reason) && active) setTargetError(codeOf(reason)); })
      .finally(() => { if (active) setLoadingTargets(false); });
    void hub.query<EnvironmentListView>(`/api/projects/${encodeURIComponent(projectId)}/environments`, () => active)
      .then(data => { if (active) setEnvDetails(data.items); })
      .catch(() => {});
    setLoadingReleases(true);
    setReleasesError("");
    void hub.query<ReleaseListView>(`/api/projects/${encodeURIComponent(projectId)}/releases`, () => active)
      .then(data => {
        if (active) {
          setReleaseItems(data.items);
          setReleasesLoaded(true);
        }
      })
      .catch(reason => {
        if (!sessionChanged(reason) && active) setReleasesError(codeOf(reason));
      })
      .finally(() => {
        if (active) setLoadingReleases(false);
      });
    return () => { active = false; };
  }, [projectId, hub.generation, canRead, snapshot?.captured_at, reload]);

  const objects = snapshot?.objects ?? [];
  const environments = useMemo(() => objects.filter(o => o.kind === "environment"), [objects]);
  const plans = useMemo(() => objects.filter(o => o.kind === "plan"), [objects]);
  const envDetailMap = useMemo(
    () => new Map(envDetails.map(item => [item.object_id, item])),
    [envDetails],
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
    const name = detail?.value.environment_id ?? shortenId(envObj.object_id, 14, 4);
    const targetName = detail?.value.target_id ?? envObj.target_id ?? "未绑定节点";
    const online = target ? target.heartbeat_status === "online" : detail?.observation_status === "current";
    const needsAction = Boolean(approval || config || attentionPlan);
    return { envObj, detail, target, approval, config, attentionPlan, runningPlan, name, targetName, online, needsAction };
  }), [environments, envDetailMap, targets, pendingApprovals, configNeeded, plans]);

  const pendingEnvCount = useMemo(() => envRows.filter(r => r.needsAction).length, [envRows]);

  const filteredRows = useMemo(() => {
    const q = search.trim().toLowerCase();
    return envRows.filter(row => {
      if (onlyPending && !row.needsAction) return false;
      if (!q) return true;
      return `${row.name} ${row.targetName} ${row.envObj.object_id}`.toLowerCase().includes(q);
    });
  }, [envRows, onlyPending, search]);

  useEffect(() => {
    if (!jumpTarget?.bindingId) return;
    if (environments.some(e => e.object_id === jumpTarget.bindingId)) {
      setSelectedBindingId(jumpTarget.bindingId);
      setOnlyPending(false);
      setSearch("");
    }
  }, [jumpTarget?.bindingId, jumpTarget?.nonce, environments]);

  const selectedRow = envRows.find(r => r.envObj.object_id === selectedBindingId)
    ?? filteredRows[0]
    ?? envRows[0];

  const releaseCount = releaseItems.length;
  const latestReleaseId = releaseItems[0]?.object_id;

  if (!snapshot) return null;

  const onlineTargets = targets.filter(t => t.heartbeat_status === "online").length;
  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");

  return (
    <div className="ch-deploy-shell">
      <div className="ch-deploy-topbar">
        <div className="ch-deploy-metrics">
          <span className="ch-metric-pill">
            <span>环境</span>
            <strong className="ch-mono">{environments.length}</strong>
          </span>
          <button
            type="button"
            className="ch-metric-pill ch-metric-pill-btn"
            title="去排障工具箱管理远端节点与隧道"
            onClick={() => nav.openToolbox("targets")}
          >
            <IconServer size={12} />
            <span>在线节点</span>
            <strong className="ch-mono" style={{ color: onlineTargets > 0 ? "var(--success-fg)" : undefined }}>
              {onlineTargets}/{targets.length}
            </strong>
          </button>
          <span className="ch-metric-pill">
            <span>待批准</span>
            <strong className="ch-mono" style={{ color: pendingApprovals.length > 0 ? "var(--warn-fg)" : undefined }}>
              {pendingApprovals.length}
            </strong>
          </span>
          <button
            type="button"
            className="ch-metric-pill ch-metric-pill-btn"
            title="打开右侧抽屉查看已打包版本"
            onClick={() => nav.openDrawer({ kind: "releases" })}
          >
            <IconPackage size={12} />
            <span>已打包版本</span>
            <strong className="ch-mono">
              {!releasesLoaded && loadingReleases ? "…" : !releasesLoaded && releasesError ? "—" : releaseCount}
            </strong>
          </button>
        </div>

        <div className="ch-btn-group">
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-icon"
            title="刷新状态"
            aria-label="刷新状态"
            disabled={loadingTargets || loadingReleases}
            onClick={() => { setReload(n => n + 1); void hub.refresh(); }}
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
            onClick={onBindEnvironment}
          >
            <IconPlus size={12} />
            <span>绑定新环境</span>
          </ActionButton>
        </div>
      </div>

      {targetError && (
        <div style={{ padding: "10px 18px 0" }}>
          <ErrorNotice code={targetError} prefix="读取远端节点状态失败" />
        </div>
      )}
      {releasesError && (
        <div style={{ padding: "10px 18px 0" }}>
          <ErrorNotice code={releasesError} prefix="读取已打包版本失败" />
        </div>
      )}

      {environments.length === 0 ? (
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
                    onClick={onBindEnvironment}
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
          <aside className="ch-env-list-pane" aria-label="环境清单">
            <div className="ch-list-header">
              <div className="ch-list-title-row">
                <h1 className="ch-list-title">发布环境</h1>
                <span className="ch-list-count">{filteredRows.length}/{environments.length}</span>
              </div>
              <div className="ch-search-box">
                <IconSearch size={13} />
                <input
                  className="ch-search-input"
                  value={search}
                  onChange={e => setSearch(e.target.value)}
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
              ) : filteredRows.map(row => {
                const selected = selectedRow?.envObj.object_id === row.envObj.object_id;
                const badgeText = row.attentionPlan
                  ? "需处理"
                  : row.approval
                    ? "待批准"
                    : row.config
                      ? "缺配置"
                      : row.runningPlan
                        ? "部署中"
                        : null;
                const badgeTone = row.attentionPlan || row.config
                  ? "danger"
                  : row.approval
                    ? "warn"
                    : "info";

                return (
                  <button
                    key={row.envObj.object_id}
                    type="button"
                    className={`ch-list-row ${selected ? "selected" : ""}`}
                    aria-pressed={selected}
                    onClick={() => setSelectedBindingId(row.envObj.object_id)}
                  >
                    <div className="ch-row-top">
                      <span style={{ display: "inline-flex", alignItems: "center", gap: 7, minWidth: 0 }}>
                        <span
                          className={`ch-env-dot ${row.online ? "online" : ""}`}
                          title={row.online ? "节点在线" : "节点离线或等待上报"}
                        />
                        <span className="ch-row-title">{row.name}</span>
                      </span>
                      {badgeText && (
                        <span className={`ch-status ${badgeTone}`} style={{ height: 19, padding: "0 6px" }}>
                          {badgeText}
                        </span>
                      )}
                    </div>
                    <div className="ch-row-meta">
                      <span className="ch-row-sub ch-mono">{row.targetName}</span>
                      <span className="ch-mono">r{row.envObj.revision}</span>
                    </div>
                  </button>
                );
              })}
            </div>
          </aside>

          {selectedRow && (
            <EnvironmentDeployCard
              key={selectedRow.envObj.object_id}
              hub={hub}
              projectId={projectId}
              envObj={selectedRow.envObj}
              initialEnvDetail={selectedRow.detail}
              target={selectedRow.target}
              plans={plans}
              latestReleaseId={latestReleaseId}
              inboxApproval={selectedRow.approval}
              inboxConfig={selectedRow.config}
              nav={nav}
              onDeployOther={bid => onDeployOther(bid)}
            />
          )}
        </div>
      )}

      {bootstrapOpen && (
        <RemoteSshBootstrapModal
          hub={hub}
          projectId={projectId}
          onBootstrapped={() => {
            setReload(n => n + 1);
            void hub.refreshStackHealth();
          }}
          close={() => setBootstrapOpen(false)}
        />
      )}
    </div>
  );
}
