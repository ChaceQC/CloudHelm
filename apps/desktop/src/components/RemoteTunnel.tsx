import { useCallback, useEffect, useRef, useState } from "react";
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
  const targetId = target.target_id;
  const installationId = target.installation_id;
  const generation = hub.generation;
  const route = `/api/projects/${encodeURIComponent(projectId)}/targets/${encodeURIComponent(targetId)}/tunnel`;
  const targetKey = `${projectId}:${targetId}:${installationId}`;

  const [view, setView] = useState<RemoteTunnelView | null>(null);
  const [working, setWorking] = useState("");
  const [error, setError] = useState("");

  const hubRef = useRef(hub);
  hubRef.current = hub;
  const reqRef = useRef(0);
  const mountedRef = useRef(true);
  const lastTargetKeyRef = useRef(targetKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  const check = useCallback(async (reconnect = false) => {
    const reqId = ++reqRef.current;
    setWorking(reconnect ? "正在重新连接…" : "正在检查回连…");
    setError("");
    try {
      const next = reconnect
        ? await hubRef.current.submitSecret<RemoteTunnelView>(`${route}/reconnect`, {
            expected_installation_id: installationId,
            operation_id: crypto.randomUUID(),
          })
        : await hubRef.current.query<RemoteTunnelView>(route);
      if (!mountedRef.current || reqRef.current !== reqId) return;
      setView(next);
    } catch (reason) {
      if (!mountedRef.current || reqRef.current !== reqId) return;
      if (!sessionChanged(reason)) setError(codeOf(reason));
    } finally {
      if (mountedRef.current && reqRef.current === reqId) setWorking("");
    }
  }, [route, installationId]);

  useEffect(() => {
    if (lastTargetKeyRef.current !== targetKey) {
      lastTargetKeyRef.current = targetKey;
      setView(null);
      setError("");
    }
    if (!generation) return;
    void check(false);
  }, [projectId, targetId, installationId, generation, targetKey, check]);

  const canReconnect = hub.can("project.manage");
  return (
    <section className="ch-card-subtle" aria-label="SSH 反向隧道">
      <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }} aria-live="polite">
        <strong>SSH 反向隧道</strong>
        {view?.status === "connected" && <StatusBadge value="online" label="已连接" />}
        {view?.status === "disconnected" && <StatusBadge value="degraded" label="已断开" />}
        {view?.status === "unconfigured" && <StatusBadge value="missing" label="未配置" />}
        {working && <StatusBadge value="running" label={working} />}
        {view && <span className="ch-muted">检查时间 <TimeText value={view.checked_at} /></span>}
        <div className="ch-btn-group" style={{ marginLeft: "auto" }}>
          <ActionButton type="button" size="sm" disabled={!!working} onClick={() => void check(false)}>
            <IconRefresh size={12} /> 检查连接
          </ActionButton>
          {view?.status === "disconnected" && (
            <ActionButton
              type="button"
              size="sm"
              variant="primary"
              disabled={!!working || !canReconnect}
              disabledReason={hub.whyCannot("project.manage")}
              onClick={() => void check(true)}
            >
              重新连接隧道
            </ActionButton>
          )}
        </div>
      </div>
      {view ? (
        <span className="ch-muted">{view.reason ?? "目标机已通过隧道访问 Hub 并核对 HTTPS 证书。"}</span>
      ) : working ? (
        <span className="ch-muted">正在检查目标机反向隧道连接状态…</span>
      ) : null}
      {error && <ErrorNotice code={error} prefix="未能确认隧道状态，请重新检查连接" />}
    </section>
  );
}
