import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { EmergencyMaintenance } from "./components/EmergencyMaintenance";
import { IconPlus, IconRefresh, IconServer } from "./components/Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { RemoteReconcileModal } from "./components/RemoteReconcileModal";
import { RemoteSshBootstrapModal } from "./components/RemoteSshBootstrapModal";
import { RemoteTunnel } from "./components/RemoteTunnel";
import type { AppNavigation } from "./lib/navigation";
import type { EmergencyMaintenanceView, TargetListItemView, TargetListView } from "./types";
import type { Hub } from "./useHub";

const TARGET_POLL_INTERVAL_MS = 4000;

function formatGib(bytes: number): string {
  return `${(bytes / (1024 ** 3)).toFixed(1)} GiB`;
}

/**
 * 判断节点是否处于等待首次心跳、等待重连上线或执行中操作的活跃状态。
 * 未绑定任何逻辑环境且心跳未过期的新节点属于正常待绑定状态，无需无意义轮询。
 */
function isTargetWaitingForOnline(target: TargetListItemView): boolean {
  if (target.active_operation_count > 0) return true;
  if (target.heartbeat_status === "stale") return true;
  if (target.binding_count === 0) return false;
  return target.heartbeat_status !== "online" || !target.last_observed_at;
}

export function RemoteTargetsPanel({
  hub,
  nav,
  onCreateEnvForTarget,
}: {
  hub: Hub;
  nav: AppNavigation;
  onCreateEnvForTarget?: (target: TargetListItemView) => void;
}) {
  const project = hub.snapshot?.project;
  const projectId = project?.project_id ?? "";
  const [targets, setTargets] = useState<TargetListItemView[]>([]);
  const [maintenance, setMaintenance] = useState<EmergencyMaintenanceView[]>([]);
  const [hasLoadedTargets, setHasLoadedTargets] = useState(false);
  const [hasLoadedMaintenance, setHasLoadedMaintenance] = useState(false);
  const [maintenanceError, setMaintenanceError] = useState("");
  const [maintenanceBgError, setMaintenanceBgError] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [backgroundError, setBackgroundError] = useState("");
  const [bootstrapOpen, setBootstrapOpen] = useState(false);
  const [reconcileTarget, setReconcileTarget] = useState<TargetListItemView | null>(null);

  const canRead = !!hub.snapshot?.available_actions.includes("resource.read");
  const maintenanceEvent = hub.events.find(event => event.aggregate_kind === "maintenance")?.cursor;

  const mountedRef = useRef(true);
  const reqSeqRef = useRef(0);
  const inFlightRef = useRef(false);
  const hasLoadedTargetsRef = useRef(false);
  const hasLoadedMaintenanceRef = useRef(false);
  const prevScopeRef = useRef("");
  const prevMaintenanceEventRef = useRef<number | undefined>(maintenanceEvent);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      inFlightRef.current = false;
      reqSeqRef.current += 1;
    };
  }, []);

  const fetchTargets = useCallback((options?: { silent?: boolean }) => {
    if (!projectId || !hub.generation || !canRead) return;
    const silent = Boolean(options?.silent);
    if (silent && inFlightRef.current) return;

    const seq = ++reqSeqRef.current;
    inFlightRef.current = true;
    const base = `/api/projects/${encodeURIComponent(projectId)}`;
    const isCurrent = () => mountedRef.current && reqSeqRef.current === seq;

    if (!silent) {
      setLoading(true);
      setError("");
      setMaintenanceError("");
    }

    void Promise.all([
      hub.query<TargetListView>(`${base}/targets`, isCurrent).then(
        data => {
          if (!isCurrent()) return;
          hasLoadedTargetsRef.current = true;
          setHasLoadedTargets(true);
          setTargets(data.items);
          setError("");
          setBackgroundError("");
        },
        reason => {
          if (!isCurrent() || sessionChanged(reason)) return;
          const code = codeOf(reason);
          if (hasLoadedTargetsRef.current) {
            setBackgroundError(code);
          } else {
            setError(code);
          }
        },
      ),
      hub.query<{ items: EmergencyMaintenanceView[] }>(`${base}/emergency-maintenance`, isCurrent).then(
        data => {
          if (!isCurrent()) return;
          hasLoadedMaintenanceRef.current = true;
          setHasLoadedMaintenance(true);
          setMaintenance(data.items);
          setMaintenanceError("");
          setMaintenanceBgError("");
        },
        reason => {
          if (!isCurrent() || sessionChanged(reason)) return;
          const code = codeOf(reason);
          if (hasLoadedMaintenanceRef.current) {
            setMaintenanceBgError(code);
          } else {
            setMaintenanceError(code);
          }
        },
      ),
    ]).finally(() => {
      if (reqSeqRef.current === seq) {
        inFlightRef.current = false;
        if (mountedRef.current && !silent) {
          setLoading(false);
        }
      }
    });
  }, [projectId, hub.generation, canRead, hub.query]);

  const fetchTargetsRef = useRef(fetchTargets);
  fetchTargetsRef.current = fetchTargets;

  const loadTargets = useCallback(() => {
    fetchTargetsRef.current({ silent: false });
  }, []);

  useEffect(() => {
    if (!projectId || !hub.generation || !canRead) return;
    const scopeKey = `${hub.generation}:${projectId}`;
    const scopeChanged = prevScopeRef.current !== scopeKey;
    prevScopeRef.current = scopeKey;
    if (scopeChanged) {
      hasLoadedTargetsRef.current = false;
      hasLoadedMaintenanceRef.current = false;
      setHasLoadedTargets(false);
      setHasLoadedMaintenance(false);
      setTargets([]);
      setMaintenance([]);
      setError("");
      setBackgroundError("");
      setMaintenanceError("");
      setMaintenanceBgError("");
    }
    fetchTargetsRef.current({ silent: !scopeChanged && hasLoadedTargetsRef.current });
  }, [projectId, hub.generation, canRead]);

  useEffect(() => {
    if (prevMaintenanceEventRef.current === maintenanceEvent) return;
    prevMaintenanceEventRef.current = maintenanceEvent;
    if (!projectId || !hub.generation || !canRead) return;
    fetchTargetsRef.current({ silent: hasLoadedTargetsRef.current });
  }, [maintenanceEvent, projectId, hub.generation, canRead]);

  const hasWaitingTargets = useMemo(
    () => targets.some(isTargetWaitingForOnline),
    [targets],
  );

  // 存在尚未收到首次心跳或等待重连上线的节点时，每 4 秒静默刷新一次；全部稳态或卸载后自动停止。
  useEffect(() => {
    if (!projectId || !hub.generation || !canRead || !hasWaitingTargets || hub.connection !== "live") {
      return;
    }
    const timer = window.setInterval(() => {
      if (typeof document !== "undefined" && document.visibilityState === "hidden") return;
      fetchTargetsRef.current({ silent: true });
    }, TARGET_POLL_INTERVAL_MS);
    return () => {
      window.clearInterval(timer);
    };
  }, [projectId, hub.generation, canRead, hasWaitingTargets, hub.connection]);

  // 窗口重新获得焦点时立即静默刷新一次，避免切回主窗口后还需手动点刷新。
  useEffect(() => {
    if (!projectId || !hub.generation || !canRead) return;
    const handleFocus = () => {
      if (hub.connection !== "live") return;
      fetchTargetsRef.current({ silent: hasLoadedTargetsRef.current });
    };
    window.addEventListener("focus", handleFocus);
    return () => {
      window.removeEventListener("focus", handleFocus);
    };
  }, [projectId, hub.generation, canRead, hub.connection]);

  if (!project) return null;
  if (!canRead) return <Callout tone="info">查看远端节点和维护记录需要读取项目资源的权限。</Callout>;

  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");
  const locked = new Set(maintenance.filter(item => item.status !== "handed_back")
    .map(item => item.report.gate.installation_id));
  const isUnboundNormal = (t: TargetListItemView) =>
    !locked.has(t.installation_id) && t.binding_count === 0 && t.heartbeat_status !== "stale";
  const isOnline = (t: TargetListItemView) =>
    !locked.has(t.installation_id) && t.binding_count > 0 && t.heartbeat_status === "online";
  const onlineCount = targets.filter(isOnline).length;
  const unboundCount = targets.filter(isUnboundNormal).length;
  const troubleshootCount = targets.length - onlineCount - unboundCount;

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>远端目标节点管理</h1>
          <p className="ch-muted">
            管理已接入的目标服务器、隧道连接和维护交还状态。
            {hasWaitingTargets && hub.connection === "live" && " 当前有节点等待上线或上报，每 4 秒自动刷新状态。"}
          </p>
        </div>
        <div className="ch-btn-group">
          <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={loadTargets}>
            <IconRefresh size={13} />
            <span>{loading ? "查询中…" : "刷新节点"}</span>
          </button>
          <ActionButton
            variant="primary"
            size="sm"
            disabled={!canManage}
            disabledReason={manageDisabledReason}
            onClick={() => setBootstrapOpen(true)}
          >
            <IconPlus size={13} />
            <span>SSH 自动引导新节点</span>
          </ActionButton>
        </div>
      </div>

      <div className="ch-stat-strip">
        <div className="ch-stat-tile">
          <span className="ch-stat-label">已登记远端目标</span>
          <span className="ch-stat-value ch-mono">{targets.length}</span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">在线</span>
          <span className="ch-stat-value ch-mono" style={{ color: onlineCount > 0 ? "var(--success-fg)" : undefined }}>
            {onlineCount}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">待绑环境（正常）</span>
          <span className="ch-stat-value ch-mono">{unboundCount}</span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">需排查</span>
          <span className="ch-stat-value ch-mono" style={{ color: troubleshootCount > 0 ? "var(--warn-fg)" : undefined }}>
            {troubleshootCount}
          </span>
        </div>
      </div>

      {!hub.snapshot?.available_actions.includes("project.manage") && (
        <Callout tone="info">安装节点、重连隧道、重新登记执行器和确认交还控制权需要项目管理权限。</Callout>
      )}

      {maintenanceError && !hasLoadedMaintenance ? (
        <ErrorNotice code={maintenanceError} prefix="读取目标机维护记录失败，请刷新节点" />
      ) : (
        <>
          {maintenanceBgError && (
            <ErrorNotice
              code={maintenanceBgError}
              prefix="后台刷新维护记录失败，暂保留上次数据"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={loadTargets}>重试</button>}
            />
          )}
          <EmergencyMaintenance hub={hub} nav={nav} projectId={project.project_id}
            items={maintenance} loading={loading && !hasLoadedMaintenance} refresh={loadTargets} />
        </>
      )}

      {error && !hasLoadedTargets && <ErrorNotice code={error} prefix="读取远端目标列表失败" />}
      {backgroundError && hasLoadedTargets && (
        <ErrorNotice
          code={backgroundError}
          prefix="后台刷新远端节点失败，暂保留上次数据"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={loadTargets}>立即重试</button>}
        />
      )}

      {targets.length === 0 && !loading ? (
        <EmptyState
          icon={<IconServer size={20} />}
          title="尚未登记任何远端目标节点"
          description="点击「SSH 自动引导新节点」，输入服务器 SSH 信息并核对指纹即可完成安装和接入。"
          action={
            <ActionButton
              variant="primary"
              disabled={!canManage}
              disabledReason={manageDisabledReason}
              onClick={() => setBootstrapOpen(true)}
            >
              <IconPlus size={13} />
              <span>SSH 自动引导新节点</span>
            </ActionButton>
          }
        />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          {targets.map(target => (
            <div className="ch-card" key={target.installation_id}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <IconServer size={15} />
                  <strong className="ch-mono" style={{ fontSize: 14 }}>{target.target_id}</strong>
                  {target.binding_count === 0 && target.heartbeat_status !== "stale" ? (
                    <StatusBadge value="never_observed" label="待绑环境（正常）" />
                  ) : (
                    <StatusBadge value={target.heartbeat_status} />
                  )}
                  <span className="ch-code-tag">版本 {target.generation}</span>
                  <span className="ch-code-tag">{target.platform}</span>
                  {locked.has(target.installation_id) && <StatusBadge value="blocked" label="维护中 · 暂停普通部署" />}
                  {target.active_operation_count > 0 && (
                    <StatusBadge value="running" label={`进行中操作 ${target.active_operation_count}`} />
                  )}
                </div>
                <div className="ch-btn-group">
                  {onCreateEnvForTarget && (
                    <ActionButton
                      size="sm"
                      variant={target.binding_count === 0 ? "primary" : "default"}
                      disabled={!canManage}
                      disabledReason={manageDisabledReason}
                      onClick={() => onCreateEnvForTarget(target)}
                    >
                      绑定逻辑环境
                    </ActionButton>
                  )}
                  <ActionButton
                    size="sm"
                    disabled={!canManage || locked.has(target.installation_id) || target.active_operation_count > 0}
                    disabledReason={manageDisabledReason ?? (locked.has(target.installation_id) ? "维护期间请先完成控制权交还"
                      : target.active_operation_count > 0 ? "请在「部署批准」核对原操作，等待节点确认停止后再重新登记" : undefined)}
                    onClick={() => setReconcileTarget(target)}
                  >
                    <IconRefresh size={12} />
                    <span>重启后重新登记节点</span>
                  </ActionButton>
                </div>
              </div>

              <KeyValueGrid
                items={[
                  { label: "安装标识", value: <IdChip value={target.installation_id} /> },
                  { label: "当前执行器实例", value: <IdChip value={target.executor_instance} /> },
                  {
                    label: "物理容量配额",
                    value: (
                      <span className="ch-mono">
                        {target.capacity.memory_mib} MiB · {(target.capacity.cpu_millicores / 1000).toFixed(2)} vCPU · {formatGib(target.capacity.disk_bytes)} · {target.capacity.pids} PIDs
                        {target.capacity.heavy_slots > 0 ? ` · ${target.capacity.heavy_slots} 重执行槽` : ""}
                        {target.capacity.preview_slots > 0 ? ` · ${target.capacity.preview_slots} 预览槽` : ""}
                      </span>
                    ),
                  },
                  { label: "已绑定环境数", value: <span className="ch-mono">{target.binding_count}</span> },
                  {
                    label: "最近心跳观察",
                    value: target.last_observed_at ? <TimeText value={target.last_observed_at} /> : (
                      <span className="ch-muted">{target.binding_count ? "等待当前执行器上报，请稍后刷新节点" : "绑定逻辑环境后才能查看心跳"}</span>
                    ),
                  },
                  { label: "镜像标识方式", value: <span className="ch-mono">{target.docker_identity_kind}</span> },
                ]}
              />
              <RemoteTunnel hub={hub} projectId={project.project_id} target={target} />
            </div>
          ))}
        </div>
      )}

      {bootstrapOpen && (
        <RemoteSshBootstrapModal
          hub={hub}
          projectId={project.project_id}
          onBootstrapped={() => {
            loadTargets();
            void hub.refreshStackHealth();
          }}
          close={() => setBootstrapOpen(false)}
        />
      )}

      {reconcileTarget && (
        <RemoteReconcileModal
          hub={hub}
          projectId={project.project_id}
          target={reconcileTarget}
          onReconciled={() => {
            loadTargets();
            void hub.refreshStackHealth();
          }}
          close={() => setReconcileTarget(null)}
        />
      )}
    </div>
  );
}
