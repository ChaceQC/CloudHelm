import { invoke, isTauri } from "@tauri-apps/api/core";
import type {
  AgentSessionKind,
  AgentSessionMetrics,
  AgentSessionState,
  AgentToolIoView,
  ProjectOperationDetailView,
} from "../../types";

export interface OperationStateBadgeMeta {
  label: string;
  tone: "info" | "warn" | "danger" | "success" | "neutral";
}

export interface ToolItemOperationSource {
  operationId?: string | null;
  argumentsSummary?: string | null;
  outputSummary?: string | null;
  summary?: string | null;
}

export interface FormattedContextAndTps {
  compact: string;
  ratioPercent: number | null;
  tone: "normal" | "warn" | "danger";
}

export interface ParsedRetrySummary {
  reason: string;
  reasonLabel: string;
  attempt: number;
  maxAttempts: number;
  delayMs: number;
}

export interface SessionStateMeta {
  label: string;
  tone: "neutral" | "info" | "success" | "warn" | "danger";
  pulse?: boolean;
}

const RETRY_SUMMARY_PREFIX = "model_request_retry:";

const TOOL_ACTION_LABELS: Record<string, string> = {
  tool: "等待外部操作",
  "task.read": "读取任务信息",
  task_read: "读取任务信息",
  submit_operation: "同步工作区",
  query_operation: "查询异步操作",
  await_operation: "等待异步操作",
  "workspace.list_directory": "列出目录",
  workspace_list_directory: "列出目录",
  "workspace.read_file": "读取文件",
  workspace_read_file: "读取文件",
  "workspace.search": "搜索代码",
  workspace_search: "搜索代码",
  "workspace.status": "查看工作区状态",
  workspace_status: "查看工作区状态",
  "workspace.diff": "查看文件差异",
  workspace_diff: "查看文件差异",
  "workspace.repo_map": "查看仓库索引",
  workspace_repo_map: "查看仓库索引",
  "workspace.create_file": "新建文件",
  workspace_create_file: "新建文件",
  "workspace.apply_patch": "编辑文件",
  workspace_apply_patch: "编辑文件",
  "workspace.delete_file": "删除文件",
  workspace_delete_file: "删除文件",
  "workspace.prepare_environment": "准备开发环境",
  workspace_prepare_environment: "准备开发环境",
  "workspace.control_environment": "控制开发环境",
  workspace_control_environment: "控制开发环境",
  "workspace.environment_status": "查看开发环境",
  workspace_environment_status: "查看开发环境",
  "workspace.environment_logs": "查看环境日志",
  workspace_environment_logs: "查看环境日志",
  "workspace.run_test": "运行测试",
  workspace_run_test: "运行测试",
  "workspace.run_lint": "静态检查",
  workspace_run_lint: "静态检查",
  "workspace.http_probe": "HTTP 探测",
  workspace_http_probe: "HTTP 探测",
  "sandbox.exec": "执行命令",
  sandbox_exec: "执行命令",
  "compose.validate": "校验 Compose",
  compose_validate: "校验 Compose",
  "workspace.dependency_plan": "检查依赖清单",
  workspace_dependency_plan: "检查依赖清单",
  "workspace.submit_candidate": "冻结候选版本",
  workspace_submit_candidate: "冻结候选版本",
  "build.request": "发起镜像构建",
  build_request: "发起镜像构建",
  "build.result": "查询构建结果",
  build_result: "查询构建结果",
  "web.search": "网页搜索",
  web_search: "网页搜索",
  "web.fetch": "抓取网页",
  web_fetch: "抓取网页",
  "subagent.spawn": "派发子 Agent",
  agent_spawn: "派发子 Agent",
  "subagent.send": "发消息给子 Agent",
  agent_send: "发消息给子 Agent",
  "subagent.status": "查看子 Agent 状态",
  agent_status: "查看子 Agent 状态",
  "subagent.wait": "等待子 Agent",
  agent_wait: "等待子 Agent",
  "subagent.integrate": "合并子 Agent 改动",
  agent_integrate: "合并子 Agent 改动",
  "subagent.cancel": "停止子 Agent",
  agent_cancel: "停止子 Agent",
  "code.list_files": "列出代码目录",
  code_list_files: "列出代码目录",
  "code.read_file": "读取代码文件",
  code_read_file: "读取代码文件",
  "code.search": "搜索基准源码",
  code_search: "搜索基准源码",
  "code.repo_map": "查看源码索引",
  code_repo_map: "查看源码索引",
  "candidate.list_directory": "列出候选目录",
  candidate_list_directory: "列出候选目录",
  "candidate.read_file": "读取候选文件",
  candidate_read_file: "读取候选文件",
  "candidate.diff": "查看候选差异",
  candidate_diff: "查看候选差异",
  "review.evidence": "查看审查证据",
  review_evidence: "查看审查证据",
  "verification.run_phase": "执行验收阶段",
  verification_run_phase: "执行验收阶段",
  "verification.finalize": "生成验收报告",
  verification_finalize: "生成验收报告",
  "verification.result": "查看验收报告",
  verification_result: "查看验收报告",
  "deployment.read_source": "读取部署源码",
  deployment_read_source: "读取部署源码",
  "deployment.check_spec": "校验部署规格",
  deployment_check_spec: "校验部署规格",
  "deployment.read_target": "读取部署目标",
  deployment_read_target: "读取部署目标",
  "deployment.read_result": "查看部署结果",
  deployment_read_result: "查看部署结果",
  "incident.read": "读取故障信息",
  incident_read: "读取故障信息",
  "incident.version": "核对故障版本",
  incident_version: "核对故障版本",
  "incident.evidence": "查看故障证据",
  incident_evidence: "查看故障证据",
};

const SESSION_KIND_LABELS: Record<AgentSessionKind, string> = {
  primary: "主会话",
  subagent_write: "写代码子 Agent",
  subagent_readonly: "只读子 Agent",
  specialist: "专员会话",
};

const SESSION_STATE_META: Record<AgentSessionState, SessionStateMeta> = {
  idle: { label: "空闲", tone: "neutral" },
  queued: { label: "排队中", tone: "info", pulse: true },
  running: { label: "运行中", tone: "info", pulse: true },
  waiting_external: { label: "等待外部执行", tone: "info", pulse: true },
  waiting_input: { label: "等待回复", tone: "warn" },
  paused: { label: "已暂停", tone: "warn" },
  failed: { label: "已失败", tone: "danger" },
  completed: { label: "已完成", tone: "success" },
};

export function formatDurationMs(ms?: number | null): string {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) {
    const sec = ms / 1000;
    return sec < 10 ? `${sec.toFixed(1)}s` : `${Math.round(sec)}s`;
  }
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return seconds > 0 ? `${minutes}m ${seconds}s` : `${minutes}m`;
}

export function formatTokenCount(n?: number | null): string {
  if (n == null || !Number.isFinite(n) || n < 0) return "—";
  if (n >= 1_000_000) {
    const val = n / 1_000_000;
    return `${val.toFixed(val >= 10 ? 1 : 2).replace(/\.?0+$/, "")}M`;
  }
  if (n >= 1_000) {
    const val = n / 1_000;
    const text = val >= 100 ? Math.round(val).toString() : val.toFixed(1).replace(/\.0$/, "");
    return `${text}k`;
  }
  return String(Math.round(n));
}

export interface FormattedContextWindow {
  text: string;
  ratioPercent: number | null;
  tone: "normal" | "warn" | "danger";
}

export function formatContextWindow(metrics?: AgentSessionMetrics | null): FormattedContextWindow {
  if (!metrics) return { text: "", ratioPercent: null, tone: "normal" };
  const ctx = typeof metrics.context_tokens === "number" && Number.isFinite(metrics.context_tokens)
    ? metrics.context_tokens
    : null;
  const win = typeof metrics.context_window_tokens === "number" && Number.isFinite(metrics.context_window_tokens) && metrics.context_window_tokens > 0
    ? metrics.context_window_tokens
    : null;
  const rawRatio = typeof metrics.context_usage_ratio === "number" && Number.isFinite(metrics.context_usage_ratio)
    ? metrics.context_usage_ratio
    : ctx !== null && win !== null
      ? ctx / win
      : null;
  const ratioPercent = rawRatio !== null ? Math.max(0, Math.round(rawRatio * 100)) : null;
  const tone: FormattedContextWindow["tone"] =
    ratioPercent !== null && ratioPercent >= 90
      ? "danger"
      : ratioPercent !== null && ratioPercent >= 75
        ? "warn"
        : "normal";

  let text = "";
  if (ctx !== null && win !== null) {
    text = `${formatTokenCount(ctx)} / ${formatTokenCount(win)}${ratioPercent !== null ? ` (${ratioPercent}%)` : ""}`;
  } else if (ctx !== null) {
    text = `${formatTokenCount(ctx)} tokens`;
  }
  return { text, ratioPercent, tone };
}

export function formatContextAndTps(metrics?: AgentSessionMetrics | null): FormattedContextAndTps {
  const ctxWindow = formatContextWindow(metrics);
  const parts: string[] = [];
  if (ctxWindow.text) parts.push(ctxWindow.text);
  if (typeof metrics?.output_tps === "number" && Number.isFinite(metrics.output_tps) && metrics.output_tps > 0) {
    parts.push(`${metrics.output_tps.toFixed(1)} tok/s`);
  }
  return {
    compact: parts.length > 0 ? parts.join(" · ") : "—",
    ratioPercent: ctxWindow.ratioPercent,
    tone: ctxWindow.tone,
  };
}

export function formatCacheHitRateFromTokens(
  inputTokens?: number | null,
  cachedTokens?: number | null,
): string {
  if (typeof inputTokens !== "number" || inputTokens <= 0 || typeof cachedTokens !== "number" || cachedTokens < 0) {
    return "—";
  }
  const pct = Math.min(100, Math.round((cachedTokens / inputTokens) * 100));
  return `${pct}%`;
}

export function formatCacheHitRate(metrics?: AgentSessionMetrics | null): string {
  if (!metrics) return "—";
  return formatCacheHitRateFromTokens(metrics.input_tokens, metrics.cached_input_tokens);
}

function retryReasonLabel(reason: string): string {
  if (reason === "http_408") return "模型请求超时 (408)";
  if (reason === "http_409") return "模型请求冲突 (409)";
  if (reason === "http_429") return "模型接口限流 (429)";
  if (reason === "http_500") return "模型服务内部错误 (500)";
  const busyMatch = /^http_(502|503|504|529)$/.exec(reason);
  if (busyMatch) return `模型服务暂时繁忙 (${busyMatch[1]})`;
  const gatewayMatch = /^http_(52[0-8])$/.exec(reason);
  if (gatewayMatch) return `模型网关暂时异常 (${gatewayMatch[1]})`;
  const httpMatch = /^http_(\d{3})$/.exec(reason);
  if (httpMatch) return `模型接口返回异常 (${httpMatch[1]})`;
  if (reason === "connect_timeout") return "连接模型服务超时";
  if (reason === "read_timeout") return "等待模型响应超时";
  if (reason === "request_timeout" || reason === "write_timeout" || reason === "pool_timeout" || reason === "timeout") {
    return "模型请求超时";
  }
  if (reason === "remote_protocol_error") return "远端连接意外中断";
  if (reason === "network_error" || reason === "connect_error" || reason === "connection_reset") {
    return "网络连接中断";
  }
  if (reason === "empty_stream") return "模型未返回内容";
  if (reason === "stream_incomplete") return "输出流中途断开";
  if (reason === "stream_error") return "流式输出异常";
  if (reason === "transient_error") return "网络或模型服务波动";
  return reason ? `模型服务异常 (${reason})` : "网络或模型服务波动";
}

export function parseRetrySummary(summary?: string | null): ParsedRetrySummary | null {
  if (!summary || !summary.startsWith(RETRY_SUMMARY_PREFIX)) return null;
  const payload = summary.slice(RETRY_SUMMARY_PREFIX.length);
  const match = /^([^:]+):(\d+)\/(\d+):(\d+)$/.exec(payload);
  let reason = "";
  let attemptRaw = "";
  let maxAttemptsRaw = "";
  let delayRaw = "";
  if (match) {
    [, reason, attemptRaw, maxAttemptsRaw, delayRaw] = match;
  } else {
    const parts = payload.split(":");
    reason = parts[0] ?? "";
    [attemptRaw = "", maxAttemptsRaw = ""] = (parts[1] ?? "").split("/");
    delayRaw = parts[2] ?? "";
  }
  const parsedAttempt = Number.parseInt(attemptRaw, 10);
  const parsedMaxAttempts = Number.parseInt(maxAttemptsRaw, 10);
  const parsedDelayMs = Number.parseInt(delayRaw, 10);
  const attempt = Number.isFinite(parsedAttempt) && parsedAttempt > 0 ? parsedAttempt : 1;
  const maxAttempts = Number.isFinite(parsedMaxAttempts) && parsedMaxAttempts > 0
    ? Math.max(parsedMaxAttempts, attempt)
    : attempt;
  const delayMs = Number.isFinite(parsedDelayMs) && parsedDelayMs >= 0 ? parsedDelayMs : 0;
  return { reason, reasonLabel: retryReasonLabel(reason), attempt, maxAttempts, delayMs };
}

export function describeToolAction(toolName?: string | null, action?: string | null): string {
  if (action && TOOL_ACTION_LABELS[action]) return TOOL_ACTION_LABELS[action];
  if (toolName && TOOL_ACTION_LABELS[toolName]) return TOOL_ACTION_LABELS[toolName];
  return action || toolName || "调用工具";
}

export function getSessionKindLabel(kind: AgentSessionKind): string {
  return SESSION_KIND_LABELS[kind] ?? kind;
}

export function getSessionStateMeta(
  state: AgentSessionState,
  sessionKind?: AgentSessionKind | null,
): SessionStateMeta {
  if (
    (sessionKind === "subagent_write" || sessionKind === "subagent_readonly")
    && (state === "waiting_input" || state === "idle" || state === "completed")
  ) {
    return { label: "已完成", tone: "success" };
  }
  return SESSION_STATE_META[state] ?? { label: state, tone: "neutral" };
}

export function isSessionActiveState(state?: AgentSessionState | null): boolean {
  return state === "queued" || state === "running" || state === "waiting_external";
}

export function isSafeHttpUrl(raw?: string | null): string | null {
  if (!raw || raw.length > 4096 || /[\s\u0000-\u001f\u007f]/.test(raw)) return null;
  if (!/^https?:\/\/[^/\\?#]/i.test(raw)) return null;
  try {
    const parsed = new URL(raw);
    if ((parsed.protocol !== "http:" && parsed.protocol !== "https:") || !parsed.hostname) return null;
    return parsed.href;
  } catch {
    return null;
  }
}

export function openSafeExternalUrl(url: string): void {
  const safe = isSafeHttpUrl(url);
  if (!safe) return;
  if (typeof isTauri === "function" && isTauri()) {
    void invoke("open_external_url", { url: safe }).catch(() => {});
  } else {
    window.open(safe, "_blank", "noopener,noreferrer");
  }
}

const OPERATION_ID_PREFIX_LABELS: ReadonlyArray<readonly [string, string]> = [
  ["workspace-dev-env-prepare-", "准备开发环境"],
  ["workspace-dev-env-dispose-", "销毁开发环境"],
  ["workspace-dev-env-resume-", "恢复开发环境"],
  ["workspace-dev-env-suspend-", "暂停开发环境"],
  ["workspace-dev-env-reset_data-", "重置开发环境数据"],
  ["workspace-dev-env-reset-", "重置开发环境数据"],
  ["workspace-dev-env-", "管理开发环境"],
  ["workspace-candidate-", "冻结候选版本"],
  ["workspace-materialize-", "准备工作区"],
  ["workspace-mutate-", "同步工作区变更"],
  ["workspace-", "工作区操作"],
  ["build-operation-", "构建容器镜像"],
  ["subagent-wait-", "等待子 Agent"],
  ["preview-stop-", "停止预览环境"],
  ["preview-", "准备预览环境"],
  ["source-push-", "推送代码到远端"],
  ["source-", "导入源码"],
  ["final-check-", "执行集成验收"],
  ["release-check-", "执行发布验证"],
  ["merge-", "合入代码变更"],
  ["deployment-", "执行环境部署"],
  ["deploy-", "执行环境部署"],
  ["restart-", "重启服务"],
  ["backup-", "备份环境数据"],
  ["restore-", "还原环境数据"],
  ["runner-warmup-", "预热 Runner"],
  ["storage-", "准备工作盘"],
];

const OPERATION_STATE_LABELS: Record<string, OperationStateBadgeMeta> = {
  pending: { label: "排队等待中", tone: "info" },
  queued: { label: "排队等待中", tone: "info" },
  accepted: { label: "已受理，等待执行", tone: "info" },
  preparing: { label: "准备环境中", tone: "info" },
  running: { label: "后台执行中", tone: "info" },
  in_progress: { label: "后台执行中", tone: "info" },
  executing: { label: "后台执行中", tone: "info" },
  applying: { label: "正在应用变更", tone: "info" },
  cleanup: { label: "清理资源中", tone: "info" },
  succeeded: { label: "已完成", tone: "success" },
  completed: { label: "已完成", tone: "success" },
  registered: { label: "已登记完成", tone: "success" },
  passed: { label: "已通过", tone: "success" },
  merged: { label: "已合入", tone: "success" },
  finished: { label: "已结束", tone: "success" },
  ended_reconciled: { label: "已核对结束", tone: "success" },
  failed: { label: "执行失败", tone: "danger" },
  failed_known: { label: "执行失败", tone: "danger" },
  rejected: { label: "已拒绝", tone: "danger" },
  conflict: { label: "存在冲突", tone: "danger" },
  unknown: { label: "结果待核对", tone: "warn" },
  needs_reconciliation: { label: "结果待核对", tone: "warn" },
  timed_out: { label: "等待超时", tone: "warn" },
  blocked: { label: "已阻塞", tone: "warn" },
  partially_applied: { label: "部分完成", tone: "warn" },
  cancelled: { label: "已取消", tone: "neutral" },
  safely_stopped: { label: "已停止", tone: "neutral" },
  closed: { label: "已关闭", tone: "neutral" },
  closed_unstarted: { label: "未启动已关闭", tone: "neutral" },
  closed_retained: { label: "已停止（数据保留）", tone: "neutral" },
  disposed: { label: "已销毁", tone: "neutral" },
  withdrawn: { label: "已撤回", tone: "neutral" },
  expired: { label: "已过期", tone: "neutral" },
  skipped: { label: "已跳过", tone: "neutral" },
  deleted: { label: "已删除", tone: "neutral" },
};

const TERMINAL_OP_STATES = new Set([
  "succeeded",
  "completed",
  "registered",
  "failed",
  "failed_known",
  "cancelled",
  "safely_stopped",
  "closed",
  "closed_unstarted",
  "closed_retained",
  "ended_reconciled",
  "rejected",
  "invalidated",
  "expired",
  "revoked",
  "merged",
  "withdrawn",
  "conflict",
  "passed",
  "changes_requested",
  "skipped",
  "disposed",
  "deleted",
]);

function readCleanOperationId(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const cleaned = value.trim().replace(/^['"`]+|['"`,;)\]}]+$/g, "");
  return cleaned.length > 0 ? cleaned : null;
}

function extractOperationIdFromText(text?: string | null): string | null {
  if (!text) return null;
  const match = /(?:^|[\s,{])operation_id=([^\s]+)/.exec(text);
  return match ? readCleanOperationId(match[1]) : null;
}

export function extractOperationIdFromToolItem(
  item?: ToolItemOperationSource | null,
  io?: Pick<AgentToolIoView, "arguments" | "output"> | null,
): string | null {
  if (!item && !io) return null;
  const direct = readCleanOperationId(item?.operationId);
  if (direct) return direct;
  if (io?.arguments && typeof io.arguments === "object" && !Array.isArray(io.arguments)) {
    const argOp = readCleanOperationId((io.arguments as Record<string, unknown>).operation_id);
    if (argOp) return argOp;
  }
  if (io?.output && typeof io.output === "object" && !Array.isArray(io.output)) {
    const outOp = readCleanOperationId((io.output as Record<string, unknown>).operation_id);
    if (outOp) return outOp;
  }
  return (
    extractOperationIdFromText(item?.argumentsSummary)
    ?? extractOperationIdFromText(item?.outputSummary)
    ?? extractOperationIdFromText(item?.summary)
  );
}

export function isQueryableAsyncOperationId(operationId?: string | null): operationId is string {
  if (!operationId) return false;
  const normalized = operationId.trim();
  if (!normalized) return false;
  return (
    !normalized.startsWith("subagent-wait-")
    && !normalized.startsWith("msg-")
    && !normalized.startsWith("prop-")
  );
}

export function describeOperationId(operationId: string): string {
  const normalized = operationId.trim();
  if (!normalized) return "异步操作";
  for (const [prefix, label] of OPERATION_ID_PREFIX_LABELS) {
    if (normalized.startsWith(prefix)) return label;
  }
  return "异步操作";
}

export function shortOperationIdTail(operationId: string): string {
  const normalized = operationId.trim();
  if (!normalized) return "";
  const dashIdx = normalized.lastIndexOf("-");
  const segment = dashIdx >= 0 && dashIdx < normalized.length - 1
    ? normalized.slice(dashIdx + 1)
    : normalized;
  return segment.length > 8 ? segment.slice(0, 8) : segment;
}

export function formatOperationShortLabel(operationId: string): string {
  const label = describeOperationId(operationId);
  const tail = shortOperationIdTail(operationId);
  return tail ? `${label} · ${tail}` : label;
}

export function formatOperationStateLabel(state: string): OperationStateBadgeMeta {
  const normalized = state.trim().toLowerCase();
  if (!normalized) return { label: "等待状态同步", tone: "neutral" };
  return OPERATION_STATE_LABELS[normalized] ?? { label: state.trim(), tone: "neutral" };
}

export function isAsyncOperationTerminalState(state?: string | null): boolean {
  if (!state) return false;
  return TERMINAL_OP_STATES.has(state.trim().toLowerCase());
}

export function isAsyncOperationQueuedState(state?: string | null): boolean {
  if (!state) return false;
  const normalized = state.trim().toLowerCase();
  return normalized === "pending" || normalized === "queued" || normalized === "accepted";
}

export function formatElapsedSeconds(seconds: number): string {
  const safe = Number.isFinite(seconds) ? Math.max(0, Math.floor(seconds)) : 0;
  if (safe < 60) return `${safe}s`;
  if (safe < 3600) {
    const minutes = Math.floor(safe / 60);
    const secs = safe % 60;
    return `${minutes}m ${String(secs).padStart(2, "0")}s`;
  }
  const hours = Math.floor(safe / 3600);
  const minutes = Math.floor((safe % 3600) / 60);
  return `${hours}h ${String(minutes).padStart(2, "0")}m`;
}

function readNestedNote(record: unknown): string | null {
  if (!record || typeof record !== "object" || Array.isArray(record)) return null;
  const obj = record as Record<string, unknown>;
  for (const key of ["failure_message", "error_message", "error", "message", "reason", "detail"]) {
    const val = obj[key];
    if (typeof val === "string" && val.trim()) return val.trim();
  }
  return null;
}

export function extractOperationDetailMessage(detail?: ProjectOperationDetailView | null): string | null {
  if (!detail) return null;
  const raw = detail.detail;
  const obs = raw?.observation;
  const execObs = raw?.execution && typeof raw.execution === "object" && !Array.isArray(raw.execution)
    ? (raw.execution as Record<string, unknown>).observation
    : null;
  const nestedNote = readNestedNote(obs) ?? readNestedNote(execObs) ?? readNestedNote(raw);
  const summaryText = detail.summary.summary?.trim() || null;
  const codeText = detail.summary.code?.trim() || null;

  const parts: string[] = [];
  if (summaryText) parts.push(summaryText);
  if (nestedNote && (!summaryText || !summaryText.includes(nestedNote))) {
    parts.push(nestedNote);
  }
  if (codeText && !parts.some(p => p.includes(codeText))) {
    parts.push(codeText);
  }
  return parts.length > 0 ? parts.join(" · ") : null;
}
