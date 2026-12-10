import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { IconPlus, IconRefresh, IconServer } from "./components/Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { RemoteReconcileModal } from "./components/RemoteReconcileModal";
import { RemoteSshBootstrapModal } from "./components/RemoteSshBootstrapModal";
import type { TargetListItemView, TargetListView } from "./types";
import type { Hub } from "./useHub";

function formatGib(bytes: number): string {
  return `${(bytes / (1024 ** 3)).toFixed(1)} GiB`;
}

export function RemoteTargetsPanel({
  hub,
  onCreateEnvForTarget,
}: {
  hub: Hub;
  onCreateEnvForTarget?: (target: TargetListItemView) => void;
}) {
  const project = hub.snapshot?.project;
  const [targets, setTargets] = useState<TargetListItemView[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [bootstrapOpen, setBootstrapOpen] = useState(false);
  const [reconcileTarget, setReconcileTarget] = useState<TargetListItemView | null>(null);

  const loadTargets = () => {
    if (!project || !hub.generation) return;
    setLoading(true);
    setError("");
    void hub.query<TargetListView>(`/api/projects/${encodeURIComponent(project.project_id)}/targets`).then(
      data => { setTargets(data.items); setLoading(false); },
      reason => {
        setLoading(false);
        if (!sessionChanged(reason)) setError(codeOf(reason));
      },
    );
  };

  useEffect(() => {
    if (project?.project_id) loadTargets();
  }, [project?.project_id, hub.generation]);

  if (!project) return null;

  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");
  const onlineCount = targets.filter(t => t.heartbeat_status === "online").length;

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>远端目标节点管理</h1>
          <p className="ch-muted">
            通过 SSH 自动打包分发并引导独立 Remote Agent（支持直连 HTTPS 与 SSH 反向隧道），或对已重启节点执行受控换代重登记。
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
          <span className="ch-stat-label">心跳在线（≤ 60s）</span>
          <span className="ch-stat-value ch-mono" style={{ color: onlineCount > 0 ? "var(--success-fg)" : undefined }}>
            {onlineCount}
          </span>
        </div>
        <div className="ch-stat-tile">
          <span className="ch-stat-label">需排查 / 尚未心跳</span>
          <span className="ch-stat-value ch-mono">{targets.length - onlineCount}</span>
        </div>
      </div>

      {!hub.snapshot?.available_actions.includes("project.manage") && (
        <Callout tone="info">当前会话为只读查看态；SSH 引导新节点与重启后换代需要 `project.manage` 权限。</Callout>
      )}

      {error && <ErrorNotice code={error} prefix="读取远端目标列表失败" />}

      {targets.length === 0 && !loading ? (
        <EmptyState
          icon={<IconServer size={20} />}
          title="尚未登记任何远端目标节点"
          description="点击右上角「SSH 自动引导新节点」，输入目标 Linux 服务器 SSH 信息并核对主机指纹，Hub 将自动打包分发 Remote Agent、配置有界存储与专属 dockerd 并完成受控登记。"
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
            <div className="ch-card" key={target.target_id}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  <IconServer size={15} />
                  <strong className="ch-mono" style={{ fontSize: 14 }}>{target.target_id}</strong>
                  <StatusBadge value={target.heartbeat_status} />
                  <span className="ch-code-tag">gen {target.generation}</span>
                  <span className="ch-code-tag">{target.platform}</span>
                  {target.active_operation_count > 0 && (
                    <StatusBadge value="running" label={`在途操作 ${target.active_operation_count}`} />
                  )}
                </div>
                <div className="ch-btn-group">
                  {onCreateEnvForTarget && (
                    <ActionButton
                      size="sm"
                      disabled={!canManage}
                      disabledReason={manageDisabledReason}
                      onClick={() => onCreateEnvForTarget(target)}
                    >
                      绑定逻辑环境
                    </ActionButton>
                  )}
                  <ActionButton
                    size="sm"
                    disabled={!canManage || target.active_operation_count > 0}
                    disabledReason={manageDisabledReason ?? (target.active_operation_count > 0 ? "请先收尾在途部署操作再换代" : undefined)}
                    onClick={() => setReconcileTarget(target)}
                  >
                    <IconRefresh size={12} />
                    <span>重启后换代核对</span>
                  </ActionButton>
                </div>
              </div>

              <KeyValueGrid
                items={[
                  { label: "安装标识 (installation_id)", value: <IdChip value={target.installation_id} /> },
                  { label: "当前执行器实例", value: <IdChip value={target.executor_instance} /> },
                  {
                    label: "物理容量配额",
                    value: (
                      <span className="ch-mono">
                        {target.capacity.memory_mib} MiB · {(target.capacity.cpu_millicores / 1000).toFixed(2)} vCPU · {formatGib(target.capacity.disk_bytes)} · {target.capacity.pids} PIDs
                      </span>
                    ),
                  },
                  { label: "已绑定环境数", value: <span className="ch-mono">{target.binding_count}</span> },
                  {
                    label: "最近心跳观察",
                    value: target.last_observed_at ? <TimeText value={target.last_observed_at} /> : <span className="ch-muted">尚无绑定环境观察</span>,
                  },
                  { label: "镜像身份口径", value: <span className="ch-mono">{target.docker_identity_kind}</span> },
                ]}
              />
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
