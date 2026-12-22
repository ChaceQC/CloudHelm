import { invoke, isTauri } from "@tauri-apps/api/core";
import { useState } from "react";
import { codeOf } from "../api";
import type { Deployment } from "../types";
import type { Hub } from "../useHub";
import { ActionButton, Callout } from "./Primitives";

const OPEN_ERRORS: Record<string, string> = {
  permission_denied: "当前账号没有此项目的部署批准权限。",
  deployed_app_not_current: "部署记录已更新，请刷新计划后打开当前版本。",
  deployed_app_not_running: "远端服务没有全部运行，请检查目标机上的应用。",
  deployed_app_route_unavailable: "这份计划没有可用的应用入口。",
  target_executor_reconciliation_pending: "节点正在核对执行器身份，请等核对完成后再打开。",
  target_observation_stale: "节点状态已过期，请检查回连并刷新计划。",
  ssh_tunnel_not_configured: "此次安装没有 SSH 隧道配置，无法从桌面访问目标机回环地址。",
  deployed_app_tunnel_unavailable: "无法建立 SSH 转发，请核对目标机身份和隧道配置。",
  deployed_app_window_unavailable: "无法打开独立窗口，请检查 Windows 上的 WebView2。",
  deployed_app_isolation_unavailable: "无法隔离应用窗口，已停止访问。",
  hub_unreachable: "无法连接 Hub，请检查桌面连接。",
};

export function DeployedApp({ hub, deployment }: { hub: Hub; deployment: Deployment }) {
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState("");
  const { plan, environment_revision: revision } = deployment;
  const site = plan.value.step_inputs.health_verify.database_revision === null;
  const blocked = hub.whyCannot("deployment.approve")
    ?? (deployment.execution_revision !== revision ? "此计划已被后续部署替代，请打开当前版本。"
      : deployment.observation_status !== "current" || deployment.observed_environment_revision !== revision
        ? "尚未收到当前版本的有效运行状态，请确认节点在线并刷新计划。"
        : !isTauri() ? "请在 Windows 桌面客户端中打开应用。" : undefined);

  async function open() {
    setOpening(true);
    setError("");
    try {
      await invoke("deployed_app_open", {
        generation: hub.generation, projectId: plan.value.project_id, planId: plan.object_id,
      });
    } catch (reason) {
      setError(OPEN_ERRORS[codeOf(reason)] ?? "无法打开应用，请刷新计划并检查目标机的服务和访问权限。");
    } finally {
      setOpening(false);
    }
  }

  return (
    <Callout tone={blocked || error ? "warn" : "info"} title={site ? "远端无库应用" : "远端便签应用"}
      action={<ActionButton type="button" variant="primary" disabled={opening || !!blocked}
        disabledReason={blocked} onClick={open}>{opening ? "正在连接…" : "打开已部署应用"}</ActionButton>}>
      {blocked ?? (error || (site ? "通过 SSH 隧道在独立窗口中打开当前站点。"
        : "将在独立窗口中打开。新增、编辑和删除会直接修改远端数据。"))}
    </Callout>
  );
}
