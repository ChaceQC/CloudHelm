import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import type { TargetListItemView } from "../types";
import type { Hub } from "../useHub";
import { IconRefresh } from "./Icons";
import { ActionButton, ErrorNotice, StatusBadge, TimeText } from "./Primitives";

interface RemoteTunnelView {
  status: "connected" | "disconnected" | "unconfigured";
  reason: string | null;
  checked_at: string;
}

export function RemoteTunnel({ hub, projectId, target }: {
  hub: Hub;
  projectId: string;
  target: TargetListItemView;
}) {
  const route = `/api/projects/${encodeURIComponent(projectId)}/targets/${encodeURIComponent(target.target_id)}/tunnel`;
  const [view, setView] = useState<RemoteTunnelView | null>(null);
  const [working, setWorking] = useState("");
  const [error, setError] = useState("");

  const check = async (reconnect = false) => {
    setWorking(reconnect ? "正在重新连接…" : "正在检查回连…");
    setError("");
    try {
      const next = reconnect
        ? await hub.submitSecret<RemoteTunnelView>(`${route}/reconnect`, {
            expected_installation_id: target.installation_id,
            operation_id: crypto.randomUUID(),
          })
        : await hub.query<RemoteTunnelView>(route);
      setView(next);
    } catch (reason) {
      setView(null);
      if (!sessionChanged(reason)) setError(codeOf(reason));
    } finally {
      setWorking("");
    }
  };

  useEffect(() => {
    if (!working) void check();
  }, [target, route, hub.generation]);

  const canReconnect = hub.can("project.manage");
  return (
    <section className="ch-card-subtle" aria-label="SSH 反向隧道">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }} aria-live="polite">
        <strong>SSH 反向隧道</strong>
        {working ? <StatusBadge value="running" label={working} /> : (
          <>
            {view?.status === "connected" && <StatusBadge value="online" label="已连接" />}
            {view?.status === "disconnected" && <StatusBadge value="degraded" label="已断开" />}
            {view?.status === "unconfigured" && <StatusBadge value="missing" label="未配置" />}
            {view && <span className="ch-muted">检查时间 <TimeText value={view.checked_at} /></span>}
          </>
        )}
        <div className="ch-btn-group" style={{ marginLeft: "auto" }}>
          <ActionButton type="button" size="sm" disabled={!!working} onClick={() => void check()}>
            <IconRefresh size={12} /> 检查连接
          </ActionButton>
          {view?.status === "disconnected" && (
            <ActionButton type="button" size="sm" variant="primary" disabled={!!working || !canReconnect}
              disabledReason={hub.whyCannot("project.manage")} onClick={() => void check(true)}>
              重新连接隧道
            </ActionButton>
          )}
        </div>
      </div>
      {!working && view && (
        <span className="ch-muted">{view.reason ?? "目标机已通过隧道访问 Hub 并核对 HTTPS 证书。"}</span>
      )}
      {error && <ErrorNotice code={error} prefix="未能确认隧道状态，请重新检查连接" />}
    </section>
  );
}
