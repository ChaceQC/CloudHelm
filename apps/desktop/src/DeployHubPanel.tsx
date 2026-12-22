import { useEffect, useMemo, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { EnvironmentDeployCard } from "./components/EnvironmentDeployCard";
import { IconChevronDown, IconPlus, IconRefresh, IconRocket, IconServer } from "./components/Icons";
import { ActionButton, EmptyState, ErrorNotice, IdChip } from "./components/Primitives";
import { RemoteSshBootstrapModal } from "./components/RemoteSshBootstrapModal";
import type { AppNavigation, DeployJumpTarget } from "./lib/navigation";
import type { ReleaseListItem, ReleaseListView, TargetListItemView, TargetListView } from "./types";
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
  const [targetError, setTargetError] = useState("");
  const [loadingTargets, setLoadingTargets] = useState(false);
  const [releaseItems, setReleaseItems] = useState<ReleaseListItem[]>([]);
  const [releasesLoaded, setReleasesLoaded] = useState(false);
  const [bootstrapOpen, setBootstrapOpen] = useState(false);
  const [reload, setReload] = useState(0);
  const [highlightedBindingId, setHighlightedBindingId] = useState<string>();

  const projectId = snapshot?.project.project_id ?? "";
  const canRead = !!snapshot?.available_actions.includes("resource.read");

  useEffect(() => {
    if (!projectId || !hub.generation || !canRead) return;
    let active = true;
    setLoadingTargets(true);
    setTargetError("");
    void hub.query<TargetListView>(`/api/projects/${encodeURIComponent(projectId)}/targets`, () => active)
      .then(data => { if (active) setTargets(data.items); })
      .catch(reason => { if (!sessionChanged(reason) && active) setTargetError(codeOf(reason)); })
      .finally(() => { if (active) setLoadingTargets(false); });
    void hub.query<ReleaseListView>(`/api/projects/${encodeURIComponent(projectId)}/releases`, () => active)
      .then(data => {
        if (active) {
          setReleaseItems(data.items);
          setReleasesLoaded(true);
        }
      })
      .catch(() => {});
    return () => { active = false; };
  }, [projectId, hub.generation, canRead, snapshot?.captured_at, reload]);

  const objects = snapshot?.objects ?? [];
  const environments = useMemo(() => objects.filter(o => o.kind === "environment"), [objects]);
  const snapshotReleases = useMemo(
    () => objects.filter(o => o.kind === "release"),
    [objects],
  );
  const plans = useMemo(() => objects.filter(o => o.kind === "plan"), [objects]);

  const jumpBindingId = environments.find(env => env.object_id === jumpTarget?.bindingId)?.object_id;
  useEffect(() => {
    setHighlightedBindingId(jumpBindingId);
    if (!jumpBindingId) return;
    document.getElementById(`env-card-${jumpBindingId}`)?.scrollIntoView({ behavior: "smooth", block: "start" });
    const timer = window.setTimeout(() => setHighlightedBindingId(undefined), 2500);
    return () => window.clearTimeout(timer);
  }, [jumpBindingId, jumpTarget?.nonce]);
  const useServerReleases = releasesLoaded && releaseItems.length >= snapshotReleases.length;
  const releaseCount = useServerReleases ? releaseItems.length : snapshotReleases.length;
  const latestReleaseId = useServerReleases
    ? releaseItems[0]?.object_id
    : snapshotReleases[0]?.object_id;

  if (!snapshot) return null;

  const pendingApprovals = hub.inbox?.pending_approvals ?? [];
  const configNeeded = hub.inbox?.config_needed ?? [];
  const onlineTargets = targets.filter(t => t.heartbeat_status === "online").length;
  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>发布与环境</h1>
          <p className="ch-muted" style={{ margin: "2px 0 0" }}>
            任务完成后会自动打包版本并为在线环境备好部署计划和 L3 预检，核对后点「批准部署」即可上线。
          </p>
        </div>

        <div className="ch-btn-group">
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={loadingTargets}
            onClick={() => { setReload(n => n + 1); void hub.refresh(); }}
          >
            <IconRefresh size={12} />
            <span>刷新状态</span>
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
            disabled={!canManage}
            disabledReason={manageDisabledReason}
            onClick={onBindEnvironment}
          >
            <IconPlus size={12} />
            <span>绑定新环境</span>
          </ActionButton>
          {environments.length > 0 && releaseCount > 0 && (
            <ActionButton
              size="sm"
              variant="primary"
              disabled={!canManage}
              disabledReason={manageDisabledReason}
              onClick={() => onDeployOther()}
            >
              <IconRocket size={12} />
              <span>部署其他版本</span>
            </ActionButton>
          )}
        </div>
      </div>

      <div className="ch-stat-strip">
        <div className="ch-stat-tile">
          <span className="ch-stat-label">已绑定环境</span>
          <span className="ch-stat-value ch-mono">{environments.length}</span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">在线远端节点</span>
          <span className="ch-stat-value ch-mono" style={{ color: onlineTargets > 0 ? "var(--success-fg)" : undefined }}>
            {onlineTargets} / {targets.length}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">待批准上线</span>
          <span className="ch-stat-value ch-mono" style={{ color: pendingApprovals.length > 0 ? "var(--warn-fg)" : undefined }}>
            {pendingApprovals.length}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">已打包版本 (Release)</span>
          <span className="ch-stat-value ch-mono">{releaseCount}</span>
        </div>
      </div>

      {targetError && <ErrorNotice code={targetError} prefix="读取远端节点状态失败" />}

      {environments.length === 0 ? (
        <div className="ch-card">
          <EmptyState
            icon={<IconServer size={22} />}
            title="还没有绑定目标环境"
            description={
              targets.length === 0
                ? "第 1 步：点击「接入新节点」通过 SSH 安装 Remote Agent；第 2 步：点击「绑定新环境」把服务器绑定成项目的发布环境（例如 staging 或 prod）。"
                : `已接入 ${targets.length} 台远端节点，现在只需点击「绑定新环境」创建逻辑环境，之后新版本就会自动备好部署计划。`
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
                    <span>第 1 步：接入新节点</span>
                  </ActionButton>
                )}
                <ActionButton
                  variant={targets.length > 0 ? "primary" : "default"}
                  disabled={!canManage}
                  disabledReason={manageDisabledReason}
                  onClick={onBindEnvironment}
                >
                  <IconPlus size={13} />
                  <span>{targets.length > 0 ? "绑定新环境" : "第 2 步：绑定新环境"}</span>
                </ActionButton>
              </div>
            }
          />
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          {environments.map(envObj => {
            const target = targets.find(t => t.target_id === envObj.target_id);
            const inboxApproval = pendingApprovals.find(a => a.binding_id === envObj.object_id);
            const inboxConfig = configNeeded.find(c => c.binding_id === envObj.object_id);
            return (
              <EnvironmentDeployCard
                key={envObj.object_id}
                hub={hub}
                projectId={projectId}
                envObj={envObj}
                target={target}
                plans={plans}
                latestReleaseId={latestReleaseId}
                inboxApproval={inboxApproval}
                inboxConfig={inboxConfig}
                highlighted={highlightedBindingId === envObj.object_id}
                nav={nav}
                onDeployOther={bid => onDeployOther(bid)}
              />
            );
          })}
        </div>
      )}

      {releaseCount > 0 && (
        <details className="ch-disclosure">
          <summary>
            <span>已打包版本列表（共 {releaseCount} 个 Release）</span>
            <IconChevronDown size={14} />
          </summary>
          <div className="ch-disclosure-body ch-checklist">
            {useServerReleases ? (
              releaseItems.slice(0, 12).map(rel => (
                <div key={rel.object_id} className="ch-check-row">
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <IdChip value={rel.object_id} onClick={() => nav.openObject(rel.object_id)} />
                    {typeof rel.value.source_commit === "string" && (
                      <span className="ch-code-inline">{rel.value.source_commit.slice(0, 8)}</span>
                    )}
                    {typeof rel.value.task_id === "string" && (
                      <IdChip value={rel.value.task_id} label="任务" onClick={() => nav.openTask(rel.value.task_id)} />
                    )}
                  </div>
                  <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openObject(rel.object_id)}>
                    查看版本详情
                  </button>
                </div>
              ))
            ) : (
              snapshotReleases.slice(0, 12).map(rel => (
                <div key={rel.object_id} className="ch-check-row">
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <IdChip value={rel.object_id} onClick={() => nav.openObject(rel.object_id)} />
                  </div>
                  <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openObject(rel.object_id)}>
                    查看版本详情
                  </button>
                </div>
              ))
            )}
          </div>
        </details>
      )}

      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
        <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.goPage("targets")}>
          远端节点维护与隧道管理
        </button>
        <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.goPage("plans")}>
          查看全部历史部署计划
        </button>
      </div>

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
