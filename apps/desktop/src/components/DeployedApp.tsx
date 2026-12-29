import { invoke, isTauri } from "@tauri-apps/api/core";
import { useEffect, useMemo, useState } from "react";
import { codeOf } from "../api";
import type { DeployedAppEndpoint, Deployment, Json } from "../types";
import type { Hub } from "../useHub";
import { IconArrowUpRight, IconMonitor } from "./Icons";
import { ActionButton } from "./Primitives";

const OPEN_ERRORS: Record<string, string> = {
  permission_denied: "当前账号没有访问该已部署应用的权限。",
  deployed_app_not_current: "部署记录已更新，请刷新计划后打开当前版本。",
  deployed_app_not_running: "远端服务没有全部运行，请检查目标机上的应用。",
  deployed_app_route_unavailable: "这份计划没有可用的应用入口。",
  deployed_app_no_http_endpoint: "当前部署没有暴露 HTTP 入口。",
  deployed_app_endpoint_not_found: "找不到所选的应用入口服务或端口，请刷新计划后重试。",
  deployed_app_access_denied: "当前请求没有访问该应用的权限。",
  deployed_app_route_denied: "应用请求路径或来源被安全策略拦截。",
  deployed_app_request_invalid: "应用请求头或请求格式无效。",
  deployed_app_request_too_large: "请求内容超过 32 MiB 上限。",
  deployed_app_response_too_large: "应用响应内容过大，已拦截。",
  deployed_app_upstream_unreachable: "无法连接到远端应用端口，请检查服务是否正常运行。",
  deployed_app_unreachable: "无法访问远端应用，请检查目标机隧道和服务状态。",
  deployed_app_service_invalid: "所选入口服务名称无效。",
  deployed_app_target_invalid: "项目、部署计划或入口端口格式无效。",
  deployed_app_windows_required: "请在 Windows 桌面客户端中打开应用。",
  target_executor_reconciliation_pending: "节点正在核对执行器身份，请等核对完成后再打开。",
  target_observation_stale: "节点状态已过期，请检查回连并刷新计划。",
  ssh_tunnel_not_configured: "此次安装没有 SSH 隧道配置，无法从桌面访问目标机回环地址。",
  deployed_app_tunnel_unavailable: "无法建立 SSH 转发，请核对目标机身份和隧道配置。",
  deployed_app_window_unavailable: "无法打开独立窗口，请检查 Windows 上的 WebView2。",
  deployed_app_isolation_unavailable: "无法隔离应用窗口，已停止访问。",
  api_schema_not_supported: "桌面端与 Hub 协议版本不兼容，请升级到同一版本。",
  session_changed: "当前连接会话已切换，请重新打开应用。",
  hub_unreachable: "无法连接 Hub，请检查桌面连接。",
};

function extractEndpoints(deployment: Deployment): DeployedAppEndpoint[] {
  const plan = deployment.plan.value;
  const fromHealth = plan.step_inputs?.health_verify?.entry_endpoints;
  const seen = new Set<string>();
  const endpoints: DeployedAppEndpoint[] = [];

  const push = (ep: DeployedAppEndpoint) => {
    if (!ep.service || !Number.isInteger(ep.published_port) || ep.published_port <= 0 || ep.published_port > 65535) return;
    const key = `${ep.service}:${ep.published_port}`;
    if (seen.has(key)) return;
    seen.add(key);
    endpoints.push(ep);
  };

  if (Array.isArray(fromHealth) && fromHealth.length > 0) {
    for (const item of fromHealth) {
      const publishedPort = Number(item.published_port ?? item.target_port ?? 0);
      push({
        service: item.service,
        published_port: publishedPort,
        target_port: item.target_port,
        host_ip: item.host_ip,
      });
    }
    if (endpoints.length > 0) return endpoints;
  }

  const services = (plan.normalized_spec?.services as Record<string, Json> | undefined) ?? {};
  for (const [serviceName, svc] of Object.entries(services)) {
    const ports = (svc?.ports as Array<Json> | undefined) ?? [];
    for (const p of ports) {
      const published = typeof p.published === "number" ? p.published : undefined;
      const target = typeof p.target === "number" ? p.target : undefined;
      const publishedPort = published ?? target ?? 0;
      push({
        service: serviceName,
        published_port: publishedPort,
        target_port: target,
        host_ip: typeof p.host_ip === "string" ? p.host_ip : undefined,
      });
    }
  }
  return endpoints;
}

function endpointKey(ep: DeployedAppEndpoint): string {
  return `${ep.service}:${ep.published_port}`;
}

function formatEndpointLabel(ep: DeployedAppEndpoint): string {
  const base = `${ep.service}:${ep.published_port}`;
  const container = ep.target_port && ep.target_port !== ep.published_port ? ` (容器 :${ep.target_port})` : "";
  return `${base}${container}`;
}

export function DeployedApp({ hub, deployment }: { hub: Hub; deployment: Deployment }) {
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState("");
  const { plan, environment_revision: revision } = deployment;
  const endpoints = useMemo(() => extractEndpoints(deployment), [deployment]);
  const [selectedKey, setSelectedKey] = useState(() => (endpoints[0] ? endpointKey(endpoints[0]) : ""));

  useEffect(() => {
    if (!endpoints.length) {
      setSelectedKey("");
    } else if (!endpoints.some(ep => endpointKey(ep) === selectedKey)) {
      setSelectedKey(endpointKey(endpoints[0]));
    }
  }, [endpoints, selectedKey]);

  const selected = endpoints.find(ep => endpointKey(ep) === selectedKey) ?? endpoints[0] ?? null;

  const blocked = endpoints.length === 0
    ? "当前部署没有暴露 HTTP 入口"
    : hub.whyCannot("resource.read")
      ?? (deployment.execution_revision !== revision ? "此计划已被后续部署替代，请打开当前版本。"
        : deployment.observation_status !== "current" || deployment.observed_environment_revision !== revision
          ? "尚未收到当前版本的有效运行状态，请确认节点在线并刷新计划。"
          : !isTauri() ? "请在 Windows 桌面客户端中打开应用。" : undefined);

  async function open() {
    if (!selected || blocked) return;
    setOpening(true);
    setError("");
    try {
      const payload: Record<string, unknown> = {
        generation: hub.generation,
        projectId: plan.value.project_id,
        planId: plan.object_id,
      };
      if (endpoints.length > 1) {
        payload.service = selected.service;
        payload.port = selected.published_port;
      }
      await invoke("deployed_app_open", payload);
    } catch (reason) {
      setError(OPEN_ERRORS[codeOf(reason)] ?? "无法打开应用，请刷新计划并检查目标机的服务和访问权限。");
    } finally {
      setOpening(false);
    }
  }

  const statusNote = blocked ?? error;

  return (
    <div className={`ch-deployed-app-bar${statusNote ? " is-warn" : ""}`}>
      <div className="ch-deployed-app-left">
        <IconMonitor size={15} className="ch-deployed-app-icon" />
        <strong className="ch-deployed-app-title">已部署应用</strong>
        {endpoints.length === 1 && selected && (
          <>
            <span className="ch-muted">·</span>
            <span className="ch-code-inline" title={formatEndpointLabel(selected)}>
              {selected.service}:{selected.published_port}
            </span>
          </>
        )}
        {endpoints.length > 1 && (
          <>
            <span className="ch-muted">·</span>
            <span className="ch-muted">{endpoints.length} 个入口</span>
          </>
        )}
        {statusNote && (
          <span className="ch-deployed-app-note" title={statusNote}>{statusNote}</span>
        )}
      </div>

      <div className="ch-btn-group ch-deployed-app-actions">
        {endpoints.length > 1 && (
          <select
            className="ch-select ch-select-sm ch-input-mono"
            aria-label="选择应用入口服务与端口"
            value={selected ? endpointKey(selected) : ""}
            disabled={opening || !!blocked}
            onChange={e => { setSelectedKey(e.target.value); setError(""); }}
          >
            {endpoints.map(ep => (
              <option key={endpointKey(ep)} value={endpointKey(ep)}>
                {formatEndpointLabel(ep)}
              </option>
            ))}
          </select>
        )}
        <ActionButton
          type="button"
          size="sm"
          variant="primary"
          disabled={opening || !!blocked}
          disabledReason={blocked}
          title="将在独立隔离窗口中打开，页面内的写操作会直接作用于远端环境"
          onClick={open}
        >
          <span>{opening ? "正在连接…" : "打开应用"}</span>
          <IconArrowUpRight size={12} />
        </ActionButton>
      </div>
    </div>
  );
}
