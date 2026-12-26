import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import type {
  DeploymentRequirements, EngineeringRef, HumanTestEnvironment, PreviewAccessParameters,
  PreviewEntryEndpoint, PreviewMode, ProjectAcceptanceConfig, ProjectPreviewConfig,
  ProjectPreviewEntry, SourceRevisionListView,
} from "../types";
import type { Hub } from "../useHub";

export const PREVIEW_PURPOSE_LABELS: Record<string, string> = {
  candidate: "候选预览",
  development: "开发预览",
  human_test: "人工测试",
};

export const PREVIEW_MODE_LABELS: Record<PreviewMode, string> = {
  web_http: "网页应用",
  api_http: "API 服务",
  none: "无在线预览（产物核验）",
};

export function previewOpenLabel(mode: "web_http" | "api_http"): string {
  return mode === "api_http" ? "打开接口文档/调试页" : "打开隔离预览";
}

export function useProjectPreview(hub: Hub, source?: EngineeringRef, sourceRevisionId?: string) {
  const project = hub.snapshot?.project.project_id;
  const actions = hub.snapshot?.available_actions;
  const canRead = hub.connection === "live" && actions?.includes("project.manage") && actions.includes("resource.read");
  const sourceId = source?.object_id;
  const commit = source?.revision;
  const [result, setResult] = useState<{
    preview?: ProjectPreviewConfig | null;
    acceptance?: ProjectAcceptanceConfig | null;
    hint?: string;
    error?: string;
  }>({});

  useEffect(() => {
    if (!project || !canRead || (!sourceRevisionId && (!sourceId || !commit))) {
      setResult({});
      return;
    }
    let current = true;
    setResult({ hint: "正在读取所选提交的预览与验收配置…" });
    const revisionsBase = `/api/projects/${encodeURIComponent(project)}/source-revisions`;
    const lookup = sourceRevisionId && sourceRevisionId.startsWith("srev-")
      ? Promise.resolve(sourceRevisionId)
      : hub.query<SourceRevisionListView>(
          sourceId ? `${revisionsBase}?repository_id=${encodeURIComponent(sourceId)}` : revisionsBase,
          () => current,
        ).then(data => {
          const matched = (commit ? data.items.find(item => item.commit_sha === commit) : undefined)
            ?? (sourceId ? data.items.find(item => item.repository_id === sourceId) : undefined)
            ?? data.items[0];
          return matched?.source_revision_id;
        });
    void lookup.then(id => id
      ? hub.postRead<DeploymentRequirements>(
          `${revisionsBase}/${encodeURIComponent(id)}/deployment-requirements`,
          commit ? { commit } : {},
        )
      : undefined,
    ).then(data => {
      if (!current) return;
      if (!data) return setResult({});
      const issue = data.issues.find(item =>
        item.field.startsWith("preview") || item.field.startsWith("acceptance") || item.code.startsWith("descriptor_"),
      );
      setResult({
        preview: data.preview,
        acceptance: data.acceptance,
        hint: issue?.message,
      });
    }, reason => {
      if (current && !sessionChanged(reason)) setResult({ error: codeOf(reason) });
    });
    return () => { current = false; };
  }, [hub.generation, project, sourceId, commit, sourceRevisionId, canRead]);

  return result;
}

export function formatPreviewEntrySummary(entry: ProjectPreviewEntry): string {
  const modeLabel = entry.mode === "api_http" ? "API" : "网页";
  const docs = entry.mode === "api_http" && entry.docs_path ? `，文档 ${entry.docs_path}` : "";
  return `${entry.name}（${modeLabel} · ${entry.service}:${entry.container_port}${docs}）`;
}

export function describeProjectPreview(preview?: ProjectPreviewConfig | null): string | null {
  if (!preview) return null;
  if (preview.mode === "none") {
    return "人工测试采用产物与报告核验。请检查候选版本的代码变更、验证结果和构建产物，无需启动在线预览。";
  }
  const entries = preview.entries ?? [];
  if (entries.length > 1) {
    const detail = entries.map(formatPreviewEntrySummary).join("、");
    return `人工测试提供 ${entries.length} 个在线预览入口：${detail}。`;
  }
  const entry = `${preview.entry_service}:${preview.container_port}`;
  if (preview.mode === "api_http") {
    const docs = preview.docs_path ? `接口文档 ${preview.docs_path}` : "接口调试页 /";
    return `人工测试采用 API 在线预览。入口 ${entry}，${docs}，健康检查 ${preview.health_path}。`;
  }
  return `人工测试采用网页在线预览。请在隔离窗口测试应用，入口 ${entry}。`;
}

export function describeProjectAcceptance(acceptance?: ProjectAcceptanceConfig | null): string {
  if (!acceptance) return "将从所选提交的 cloudhelm.project.json 自动读取验收配置。";
  if (acceptance.mode === "none") {
    return "自动验收：未配置（none），合入与核验直接以成功构建产物为准。";
  }
  const cmdCount = acceptance.commands?.length ?? 0;
  const httpCount = acceptance.http_checks?.length ?? 0;
  const parts: string[] = [];
  if (cmdCount > 0) parts.push(`${cmdCount} 条命令检查`);
  if (httpCount > 0) parts.push(`${httpCount} 项 HTTP 检查`);
  const modeLabel = acceptance.mode === "commands" ? "命令验收" : "HTTP 验收";
  return `自动验收：${modeLabel}${parts.length ? `（${parts.join("，")}）` : ""}。`;
}

export function previewEntryUrl(entry: PreviewEntryEndpoint): string {
  const base = entry.entry_origin.replace(/\/+$/, "");
  if (entry.mode === "api_http" && entry.docs_path) {
    return `${base}${entry.docs_path}`;
  }
  return `${base}/`;
}

export function environmentEntries(env: HumanTestEnvironment): PreviewEntryEndpoint[] {
  if (env.entries && env.entries.length > 0) return env.entries;
  if (!env.entry_origin) return [];
  return [{
    name: env.entry_service,
    service: env.entry_service,
    port: 0,
    mode: env.preview_mode,
    entry_origin: env.entry_origin,
    health_path: env.health_path,
    docs_path: env.docs_path,
  }];
}

export const PREVIEW_REVOCATION_STATES: Record<string, string> = {
  effective: "已确认",
  effective_late: "已确认 · 超时后完成",
  pending: "待确认",
  pending_time_unknown: "无法核对断开耗时",
  timed_out: "待确认 · 已超时",
};

export const PREVIEW_ACCESS_HINTS: Record<NonNullable<HumanTestEnvironment["my_access"]>, string> = {
  pending_redemption: "请在隔离窗口完成身份验证，然后刷新访问状态。",
  redeemed: "已完成身份验证。请在隔离窗口点击「进入应用预览」。若窗口已关闭，请先撤销本次访问，再重新打开。",
  expired: "本次访问已过期，请先撤销原授权，等代理确认断开后再重新打开。",
  revoking: "已请求撤销。请刷新环境，等代理确认断开后再重新打开。",
};

export const PREVIEW_START_HINTS: Record<string, string> = {
  human_test_verification_required: "请先通过正式验收，并在任务中采用当前候选的验收报告。",
  project_integration_required: "请先将候选提交到项目合并队列，完成最终验收和合入。",
  project_integration_not_accepted: "最终候选尚未获批并合入。请先查看合并队列。",
  preview_profile_not_supported: "当前候选没有可用的预览配置，请核对项目的预览与运行配置。",
  preview_environment_binding_forbidden: "预览不能使用部署环境。请移除项目描述中的 preview.env_binding_id，再构建候选版本。",
  preview_not_applicable: "该项目不提供在线预览，请通过验证报告与构建产物完成核验。",
  formal_preview_not_registered: "当前 Hub 未启用正式预览。请连接已登记隔离路线和 HTTPS 入口的 Hub。",
  formal_preview_runner_not_registered: "请联系管理员核对预览 Runner 和存储登记。",
  formal_preview_runner_limits_unsupported: "预览配额不足。请联系管理员核对 Runner 和共享资源池的预览槽与资源上限。",
  preview_clock_unavailable: "Hub 本机单调时钟不可用或出现异常，已暂停开放预览。请检查运行环境并重启 Hub。",
};

export interface StopPreviewOutcome {
  ok: boolean;
  environment?: HumanTestEnvironment;
  error?: string;
}

export async function stopPreviewEnvironment(hub: Hub, environmentId: string): Promise<StopPreviewOutcome> {
  const encoded = encodeURIComponent(environmentId);
  let params: PreviewAccessParameters;
  try {
    params = await hub.query<PreviewAccessParameters>(`/api/preview-environments/${encoded}/access-request`);
  } catch (reason) {
    if (sessionChanged(reason)) return { ok: false };
    return { ok: false, error: codeOf(reason) };
  }

  const outcome = await hub.command(`/api/preview-environments/${encoded}/stop`, {
    expected_version: params.expected_version,
    expected_control_revision: params.expected_control_revision,
    expected_input_validity_revision: params.expected_input_validity_revision,
    expected_environment_revision: params.expected_environment_revision,
  });

  if (!outcome.ok) {
    return { ok: false, error: outcome.error };
  }

  hub.closePreviews();
  const environment = outcome.receipt?.result.environment as HumanTestEnvironment | undefined;
  return { ok: true, environment };
}
