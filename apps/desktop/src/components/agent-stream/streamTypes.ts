import type { AgentRunDetail } from "../../hub-contract.generated";
import type { AgentRunStreamChunk } from "../../types";

export interface ReducedAgentStream {
  thinkingText: string;
  outputText: string;
  latestRequest: AgentRunStreamChunk | null;
  steps: AgentRunStreamChunk[];
  truncated: boolean;
  handoffStarted: boolean;
}

export type StreamFilterKind = "all" | "reply" | "tool" | "thinking" | "issue";

export type ToolFeedSegment = {
  kind: "tool";
  key: string;
  seq: number;
  toolCallId: string | null;
  toolName: string;
  toolStatus: string | null;
  argumentsSummary: string | null;
  outputSummary: string | null;
  durationMs: number | null;
  ok: boolean | null;
  operationId: string | null;
  summaries: string[];
  completed: boolean;
};

export interface ParsedRetrySummary {
  reason: string;
  reasonLabel: string;
  attempt: number;
  maxAttempts: number;
  delayMs: number;
}

export type RetryFeedSegment = {
  kind: "retry";
  key: string;
  seq: number;
  reason: string;
  reasonLabel: string;
  attempt: number;
  maxAttempts: number;
  delayMs: number;
};

export type FeedSegment =
  | {
      kind: "request";
      key: string;
      seq: number;
      requestSequence: number | null;
      modelName: string | null;
      apiProtocol: string | null;
    }
  | RetryFeedSegment
  | { kind: "thinking"; key: string; seq: number; text: string }
  | { kind: "text"; key: string; seq: number; text: string }
  | ToolFeedSegment;

export interface LiveTokenSummary {
  inputTokens: number;
  outputTokens: number;
  cachedInputTokens: number;
  requestCount: number;
}

export interface LiveSnapshot extends ReducedAgentStream {
  segments: FeedSegment[];
  chunkCount: number;
  tokens: LiveTokenSummary;
}

export interface RunStreamStats {
  toolCount: number;
  failedToolCount: number;
  retryCount: number;
  thinkingCount: number;
  replyCount: number;
  inputTokens: number;
  outputTokens: number;
  cachedInputTokens: number;
  requestCount: number;
  costLabel: string | null;
}

export interface StreamAccumulator {
  chunks: AgentRunStreamChunk[];
  seenSeqs: Set<number>;
  maxSeq: number;
  thinkingText: string;
  outputText: string;
  pendingThinkingSep: string | null;
  pendingOutputSep: string | null;
  latestRequest: AgentRunStreamChunk | null;
  steps: AgentRunStreamChunk[];
  segments: FeedSegment[];
  toolSegmentIndex: Map<string, number>;
  truncated: boolean;
  handoffStarted: boolean;
  tokens: LiveTokenSummary;
}

const RETRY_SUMMARY_PREFIX = "model_request_retry:";

export const TOOL_STATUS_LABELS: Record<string, string> = {
  streaming: "生成参数",
  executing: "执行中",
  returned: "已返回",
  retry: "参数重试",
  deferred: "等待长操作",
};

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
  return reason ? `网络或模型服务异常 (${reason})` : "网络或模型服务异常";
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

export function formatDurationMs(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) {
    const sec = ms / 1000;
    return `${sec < 10 ? sec.toFixed(1) : Math.round(sec)} s`;
  }
  const minutes = Math.floor(ms / 60_000);
  const seconds = Math.round((ms % 60_000) / 1000);
  return seconds > 0 ? `${minutes} 分 ${seconds} 秒` : `${minutes} 分`;
}

export function isTerminalRunState(state: string | undefined): boolean {
  return state === "succeeded" || state === "failed" || state === "interrupted";
}

export function buildWaitingPlaceholder(reduced: ReducedAgentStream, isContinuation = false): string {
  if (reduced.handoffStarted) return "正在生成交接结论，完成后将更新下方交接卡片…";
  const latestStep = reduced.steps.at(-1);
  const latestRetry = latestStep?.kind === "request_started" ? parseRetrySummary(latestStep.summary) : null;
  if (latestRetry) {
    const waitPart = latestRetry.delayMs > 0 ? `，${formatDurationMs(latestRetry.delayMs)} 后` : "，即将";
    return `模型请求遇到问题（${latestRetry.reasonLabel}）${waitPart}第 ${latestRetry.attempt}/${latestRetry.maxAttempts} 次重试…`;
  }
  if (latestStep?.kind === "tool_call") {
    return `正在调用工具 ${latestStep.tool_name ?? "tool"}（${TOOL_STATUS_LABELS[latestStep.tool_status ?? "executing"] ?? "执行中"}）…`;
  }
  if (reduced.thinkingText) return "正在思考中，等待可见输出或工具调用…";
  if (reduced.latestRequest) return `等待第 ${reduced.latestRequest.request_sequence ?? 1} 次模型响应…`;
  return isContinuation ? "正在承接上一轮进度并请求模型…" : "等待 Worker 开始推进…";
}

export function computeRunStreamStats(
  mergedSegments: readonly FeedSegment[],
  liveTokens: LiveTokenSummary,
  statusRequestCount: number,
  runDetail?: AgentRunDetail | null,
): RunStreamStats {
  let toolCount = 0;
  let failedToolCount = 0;
  let retryCount = 0;
  let thinkingCount = 0;
  let replyCount = 0;
  for (const seg of mergedSegments) {
    if (seg.kind === "tool") {
      toolCount += 1;
      if (seg.ok === false) failedToolCount += 1;
    } else if (seg.kind === "retry") retryCount += 1;
    else if (seg.kind === "thinking") thinkingCount += 1;
    else if (seg.kind === "text") replyCount += 1;
  }
  let inputTokens = liveTokens.inputTokens;
  let outputTokens = liveTokens.outputTokens;
  let cachedInputTokens = liveTokens.cachedInputTokens;
  let requestCount = Math.max(liveTokens.requestCount, statusRequestCount);
  let costLabel: string | null = null;
  if (runDetail && runDetail.requests.length > 0) {
    let detailIn = 0;
    let detailOut = 0;
    let detailCached = 0;
    let knownCost = 0;
    let hasCost = false;
    let currency = "";
    for (const req of runDetail.requests) {
      if (req.input_tokens) detailIn += req.input_tokens;
      if (req.output_tokens) detailOut += req.output_tokens;
      if (req.cached_input_tokens) detailCached += req.cached_input_tokens;
      const rawCost = req.billed_amount ?? req.calculated_cost;
      if (rawCost && Number.isFinite(Number(rawCost))) {
        knownCost += Number(rawCost);
        hasCost = true;
        if (req.billed_currency) currency = req.billed_currency;
      }
    }
    inputTokens = Math.max(inputTokens, detailIn);
    outputTokens = Math.max(outputTokens, detailOut);
    cachedInputTokens = Math.max(cachedInputTokens, detailCached);
    requestCount = Math.max(requestCount, runDetail.request_count, runDetail.requests.length);
    if (hasCost) costLabel = `${knownCost.toFixed(4).replace(/\.?0+$/, "")}${currency ? ` ${currency}` : ""}`;
  }
  return {
    toolCount,
    failedToolCount,
    retryCount,
    thinkingCount,
    replyCount,
    inputTokens,
    outputTokens,
    cachedInputTokens,
    requestCount,
    costLabel,
  };
}
