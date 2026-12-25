import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useEffect, useMemo, useRef, useState } from "react";
import type { AgentRunDetail } from "../agent-contract.generated";
import { apiProtocolStreamLabel, reasoningEffortLabel, serviceTierLabel } from "../lib/modelOptions";
import type { AppNavigation } from "../lib/navigation";
import { buildOperationJump } from "../lib/navigation";
import { explainCode } from "../lib/status";
import { useTaskMergeQueue } from "../lib/useTaskMergeQueue";
import type { AgentRunStreamChunk, AgentRunStreamNotice, AgentRunStreamStatus, Task } from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown, IconChevronRight } from "./Icons";
import { MarkdownView } from "./MarkdownView";
import { MergeEnqueueModal } from "./MergeEnqueueModal";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge } from "./Primitives";

export interface ReducedAgentStream {
  thinkingText: string;
  outputText: string;
  latestRequest: AgentRunStreamChunk | null;
  steps: AgentRunStreamChunk[];
  truncated: boolean;
  handoffStarted: boolean;
}

type ToolFeedSegment = {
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

type FeedSegment =
  | {
      kind: "request";
      key: string;
      seq: number;
      requestSequence: number | null;
      modelName: string | null;
      apiProtocol: string | null;
    }
  | { kind: "thinking"; key: string; seq: number; text: string }
  | { kind: "text"; key: string; seq: number; text: string }
  | ToolFeedSegment;

interface LiveSnapshot extends ReducedAgentStream {
  segments: FeedSegment[];
  chunkCount: number;
}

interface StreamAccumulator {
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
}

const TOOL_STATUS_LABELS: Record<string, string> = {
  streaming: "生成参数",
  executing: "执行中",
  returned: "已返回",
  retry: "参数重试",
  deferred: "等待长操作",
};

const TOOL_EVENT_LABELS = { call: "调用", return: "返回", retry: "重试" } as const;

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

function resetReducedFields(acc: StreamAccumulator): void {
  acc.thinkingText = "";
  acc.outputText = "";
  acc.pendingThinkingSep = null;
  acc.pendingOutputSep = null;
  acc.latestRequest = null;
  acc.steps = [];
  acc.segments = [];
  acc.toolSegmentIndex.clear();
  acc.truncated = false;
  acc.handoffStarted = false;
}

function pushUniqueSummary(list: string[], value?: string | null): void {
  if (!value) return;
  if (!list.includes(value)) list.push(value);
}

function applyChunk(acc: StreamAccumulator, chunk: AgentRunStreamChunk): void {
  if (chunk.kind === "thinking_delta" && chunk.text) {
    if (acc.pendingThinkingSep) {
      acc.thinkingText += acc.pendingThinkingSep;
      acc.pendingThinkingSep = null;
    }
    acc.thinkingText += chunk.text;
    const last = acc.segments[acc.segments.length - 1];
    if (last && last.kind === "thinking") {
      last.text += chunk.text;
    } else {
      acc.segments.push({ kind: "thinking", key: `think:${chunk.seq}`, seq: chunk.seq, text: chunk.text });
    }
  } else if (chunk.kind === "text_delta" && chunk.text) {
    if (acc.pendingOutputSep) {
      acc.outputText += acc.pendingOutputSep;
      acc.pendingOutputSep = null;
    }
    acc.outputText += chunk.text;
    const last = acc.segments[acc.segments.length - 1];
    if (last && last.kind === "text") {
      last.text += chunk.text;
    } else {
      acc.segments.push({ kind: "text", key: `text:${chunk.seq}`, seq: chunk.seq, text: chunk.text });
    }
  } else if (chunk.kind === "request_started") {
    const seqLabel = `\n\n--- 第 ${chunk.request_sequence ?? "?"} 次流式请求 ---\n`;
    if (acc.thinkingText.length > 0) acc.pendingThinkingSep = seqLabel;
    if (acc.outputText.length > 0) acc.pendingOutputSep = seqLabel;
    acc.latestRequest = chunk;
    acc.steps.push(chunk);
    acc.segments.push({
      kind: "request",
      key: `req:${chunk.seq}`,
      seq: chunk.seq,
      requestSequence: chunk.request_sequence ?? null,
      modelName: chunk.model_name ?? null,
      apiProtocol: chunk.api_protocol ?? null,
    });
  } else if (chunk.kind === "tool_call" || chunk.kind === "tool_result") {
    acc.steps.push(chunk);
    const callId = chunk.tool_call_id ?? null;
    const existingIdx = callId ? acc.toolSegmentIndex.get(callId) : undefined;
    let target: ToolFeedSegment;
    if (existingIdx !== undefined && acc.segments[existingIdx]?.kind === "tool") {
      target = acc.segments[existingIdx] as ToolFeedSegment;
    } else {
      target = {
        kind: "tool",
        key: callId ? `tool:${callId}` : `tool-seq:${chunk.seq}`,
        seq: chunk.seq,
        toolCallId: callId,
        toolName: chunk.tool_name ?? "tool",
        toolStatus: chunk.tool_status ?? (chunk.kind === "tool_result" ? "returned" : "executing"),
        argumentsSummary: null,
        outputSummary: null,
        durationMs: null,
        ok: null,
        operationId: null,
        summaries: [],
        completed: false,
      };
      if (callId) acc.toolSegmentIndex.set(callId, acc.segments.length);
      acc.segments.push(target);
    }
    if (chunk.tool_name) target.toolName = chunk.tool_name;
    if (chunk.tool_status) target.toolStatus = chunk.tool_status;
    if (chunk.arguments_summary) target.argumentsSummary = chunk.arguments_summary;
    if (chunk.output_summary) target.outputSummary = chunk.output_summary;
    if (chunk.duration_ms != null) target.durationMs = chunk.duration_ms;
    if (chunk.ok != null) target.ok = chunk.ok;
    if (chunk.operation_id) target.operationId = chunk.operation_id;
    pushUniqueSummary(target.summaries, chunk.summary);
    if (chunk.kind === "tool_result") target.completed = true;
  } else if (chunk.kind === "handoff_started") {
    acc.handoffStarted = true;
    acc.steps.push(chunk);
  } else if (chunk.kind === "truncated") {
    acc.truncated = true;
  }
}

function createAccumulator(initialChunks?: readonly AgentRunStreamChunk[]): StreamAccumulator {
  const acc: StreamAccumulator = {
    chunks: [],
    seenSeqs: new Set<number>(),
    maxSeq: 0,
    thinkingText: "",
    outputText: "",
    pendingThinkingSep: null,
    pendingOutputSep: null,
    latestRequest: null,
    steps: [],
    segments: [],
    toolSegmentIndex: new Map<string, number>(),
    truncated: false,
    handoffStarted: false,
  };
  if (initialChunks) {
    for (const chunk of initialChunks) {
      appendChunk(acc, chunk);
    }
  }
  return acc;
}

function appendChunk(acc: StreamAccumulator, chunk: AgentRunStreamChunk): boolean {
  if (acc.seenSeqs.has(chunk.seq)) return false;
  acc.seenSeqs.add(chunk.seq);
  acc.chunks.push(chunk);
  if (chunk.seq > acc.maxSeq) {
    // 顺序到达直接增量追加，避免全量排序与重算
    acc.maxSeq = chunk.seq;
    applyChunk(acc, chunk);
  } else {
    // 仅乱序到达时重排并重建聚合状态
    acc.chunks.sort((a, b) => a.seq - b.seq);
    acc.maxSeq = acc.chunks[acc.chunks.length - 1]?.seq ?? 0;
    resetReducedFields(acc);
    for (const item of acc.chunks) {
      applyChunk(acc, item);
    }
  }
  return true;
}

function snapshotLive(acc: StreamAccumulator): LiveSnapshot {
  return {
    thinkingText: acc.thinkingText,
    outputText: acc.outputText,
    latestRequest: acc.latestRequest,
    steps: acc.steps.slice(),
    truncated: acc.truncated,
    handoffStarted: acc.handoffStarted,
    segments: acc.segments.map(seg =>
      seg.kind === "tool" ? { ...seg, summaries: seg.summaries.slice() } : { ...seg },
    ),
    chunkCount: acc.chunks.length,
  };
}

export function reduceAgentStreamChunks(chunks: readonly AgentRunStreamChunk[]): ReducedAgentStream {
  const acc = createAccumulator();
  for (const chunk of chunks) {
    applyChunk(acc, chunk);
  }
  return {
    thinkingText: acc.thinkingText,
    outputText: acc.outputText,
    latestRequest: acc.latestRequest,
    steps: acc.steps.slice(),
    truncated: acc.truncated,
    handoffStarted: acc.handoffStarted,
  };
}

function isTerminalState(state: string | undefined): boolean {
  return state === "succeeded" || state === "failed" || state === "interrupted";
}

function buildWaitingPlaceholder(reduced: ReducedAgentStream): string {
  if (reduced.handoffStarted) {
    return "正在生成交接结论，完成后将更新下方交接卡片…";
  }
  const latestStep = reduced.steps.at(-1);
  if (latestStep?.kind === "tool_call") {
    return `正在调用工具 ${latestStep.tool_name ?? "tool"}（${TOOL_STATUS_LABELS[latestStep.tool_status ?? "executing"] ?? "执行中"}）…`;
  }
  if (reduced.thinkingText) {
    return "正在思考中，等待可见输出或工具调用…";
  }
  return reduced.latestRequest
    ? `等待第 ${reduced.latestRequest.request_sequence ?? 1} 次模型响应…`
    : "等待 Worker 开始推进…";
}

interface PersistedToolInfo {
  toolCallId: string;
  toolName: string;
  argumentsSummary: string | null;
  outputSummary: string | null;
  durationMs: number | null;
  ok: boolean | null;
  operationId: string | null;
  summaries: string[];
  eventKinds: ("call" | "return" | "retry")[];
  completed: boolean;
}

function buildPersistedToolGroups(timeline: AgentRunDetail["tool_timeline"]): PersistedToolInfo[] {
  const map = new Map<string, PersistedToolInfo>();
  for (const ev of timeline) {
    let group = map.get(ev.tool_call_id);
    if (!group) {
      group = {
        toolCallId: ev.tool_call_id,
        toolName: ev.tool_name,
        argumentsSummary: null,
        outputSummary: null,
        durationMs: null,
        ok: null,
        operationId: null,
        summaries: [],
        eventKinds: [],
        completed: false,
      };
      map.set(ev.tool_call_id, group);
    }
    group.eventKinds.push(ev.kind);
    if (ev.arguments_summary) group.argumentsSummary = ev.arguments_summary;
    if (ev.output_summary) group.outputSummary = ev.output_summary;
    if (ev.duration_ms != null) group.durationMs = ev.duration_ms;
    if (ev.ok != null) group.ok = ev.ok;
    if (ev.operation_id) group.operationId = ev.operation_id;
    pushUniqueSummary(group.summaries, ev.summary);
    if (ev.kind === "return") group.completed = true;
  }
  return [...map.values()];
}

function ToolCallCard({
  segment,
  expanded,
  onToggle,
  onOpenOperation,
}: {
  segment: ToolFeedSegment;
  expanded: boolean;
  onToggle: () => void;
  onOpenOperation: (operationId: string) => void;
}) {
  const failed = segment.ok === false;
  const previewText = segment.argumentsSummary
    ?? (segment.summaries.length > 0 ? explainCode(segment.summaries[0]).title : null);

  const badge = (() => {
    if (segment.ok === true) {
      return <span className="ch-status success" style={{ height: 19, padding: "0 6px" }}>成功</span>;
    }
    if (segment.ok === false) {
      return <span className="ch-status danger" style={{ height: 19, padding: "0 6px" }}>失败</span>;
    }
    if (segment.completed) {
      return <span className="ch-status neutral" style={{ height: 19, padding: "0 6px" }}>已返回</span>;
    }
    const label = TOOL_STATUS_LABELS[segment.toolStatus ?? "executing"] ?? segment.toolStatus ?? "执行中";
    return <span className="ch-status info" style={{ height: 19, padding: "0 6px" }}>{label}</span>;
  })();

  const hasDetailBody = Boolean(
    segment.argumentsSummary || segment.outputSummary || segment.summaries.length > 0 || segment.operationId || segment.toolCallId,
  );

  return (
    <div className={`ch-tool-card ${failed ? "failed" : ""}`}>
      <button
        type="button"
        className="ch-tool-card-head"
        aria-expanded={expanded}
        onClick={onToggle}
      >
        <span className="ch-tool-card-main">
          {expanded ? <IconChevronDown size={13} /> : <IconChevronRight size={13} />}
          <span className="ch-code-inline" style={{ fontWeight: 600 }}>{segment.toolName}</span>
          {previewText && (
            <span className="ch-tool-card-args" title={previewText}>{previewText}</span>
          )}
        </span>
        <span className="ch-tool-card-meta">
          {segment.durationMs != null && (
            <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>{formatDurationMs(segment.durationMs)}</span>
          )}
          {badge}
        </span>
      </button>

      {expanded && (
        <div className="ch-tool-card-body">
          {segment.argumentsSummary && (
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="ch-muted">调用参数摘要</span>
              <pre className="ch-tool-output-pre">{segment.argumentsSummary}</pre>
            </div>
          )}

          {segment.outputSummary && (
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="ch-muted">执行输出摘要</span>
              <pre className="ch-tool-output-pre">{segment.outputSummary}</pre>
            </div>
          )}

          {segment.summaries.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
              <span className="ch-muted">执行状态说明</span>
              {segment.summaries.map((item, idx) => {
                const info = explainCode(item);
                return (
                  <div key={`${item}-${idx}`} style={{ color: "var(--text-secondary)", lineHeight: 1.45 }}>
                    {info.title}
                    {info.title !== item && <> <span className="ch-code-tag">{item}</span></>}
                  </div>
                );
              })}
            </div>
          )}

          {!segment.argumentsSummary && !segment.outputSummary && segment.summaries.length === 0 && (
            <span className="ch-muted">
              {hasDetailBody ? "该次工具调用未记录额外的参数或输出摘要。" : "暂无详细记录。"}
            </span>
          )}

          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            {segment.toolCallId && <IdChip value={segment.toolCallId} label="Call" />}
            {segment.operationId && (
              <IdChip
                value={segment.operationId}
                label="Op"
                onClick={() => onOpenOperation(segment.operationId!)}
                jumpTitle="前往操作核对查看该工具操作"
              />
            )}
            {segment.durationMs != null && (
              <span className="ch-muted ch-mono">耗时 {formatDurationMs(segment.durationMs)}</span>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function HandoffCandidateEnqueue({
  run,
  candidateOp,
  hub,
  task,
  nav,
}: {
  run: AgentRunDetail;
  candidateOp: string;
  hub: Hub;
  task: Task;
  nav: AppNavigation;
}) {
  const [enqueue, setEnqueue] = useState(false);
  const { view, error } = useTaskMergeQueue(hub, task);
  const candidate = view?.candidates.find(
    item => item.freeze_operation_id === candidateOp && item.binding.work_item_id === run.work_item_id,
  );
  const entry = view?.entries.find(
    item =>
      item.candidate.freeze_operation_id === candidateOp
      && item.candidate.binding.work_item_id === run.work_item_id
      && item.state !== "withdrawn",
  );

  return (
    <>
      <div className="ch-btn-group">
        {error && <ErrorNotice code={error} prefix="读取候选失败" />}
        {!view && !error && <span className="ch-muted">正在核对工作区保存的候选…</span>}
        {(candidate || entry) && (
          <IdChip value={candidate?.candidate_id ?? entry?.candidate.candidate_id} label="候选版本" />
        )}
        {entry ? (
          <>
            <StatusBadge value={entry.state} />
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => nav.openMergeQueue(entry.entry_id, task.task_id)}
            >
              查看合入记录
            </button>
          </>
        ) : candidate ? (
          <ActionButton
            size="sm"
            variant="primary"
            disabled={!hub.can("candidate.submit")}
            disabledReason={hub.whyCannot("candidate.submit")}
            onClick={() => setEnqueue(true)}
          >
            加入合并队列
          </ActionButton>
        ) : view && (
          <span className="ch-muted">当前没有与这次操作匹配的有效候选，请核对候选操作和最新工作区。</span>
        )}
      </div>

      {enqueue && candidate && (
        <MergeEnqueueModal
          hub={hub}
          tasks={[task]}
          initialTaskId={task.task_id}
          initialCandidateId={candidate.candidate_id}
          close={() => setEnqueue(false)}
          onSuccess={id => nav.openMergeQueue(id, task.task_id)}
        />
      )}
    </>
  );
}

function HandoffConversationBlock({
  run,
  hub,
  task,
  nav,
  onOpenOperation,
}: {
  run: AgentRunDetail;
  hub?: Hub;
  task?: Task;
  nav: AppNavigation;
  onOpenOperation: (operationId: string) => void;
}) {
  const handoff = run.handoff;
  if (!handoff) return null;
  const candidateOp = handoff.candidate_operation_id ?? null;

  return (
    <div className="ch-conv-block handoff">
      <div className="ch-conv-block-head">
        <strong>交接结论</strong>
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          <span className="ch-code-tag" title={handoff.reason}>
            {explainCode(handoff.reason).title}
          </span>
          {handoff.tool_calls != null && (
            <span className="ch-code-tag">工具调用 {handoff.tool_calls} 次</span>
          )}
          {handoff.repeated_feedback_calls != null && handoff.repeated_feedback_calls > 0 && (
            <span className="ch-code-tag">
              重复反馈 {handoff.repeated_feedback_calls}
              {handoff.max_no_progress_calls != null ? ` / ${handoff.max_no_progress_calls}` : ""}
            </span>
          )}
        </div>
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        <div>
          <div className="ch-muted" style={{ fontSize: 12, marginBottom: 4 }}>结论摘要</div>
          <MarkdownView content={handoff.summary} />
        </div>
        <div>
          <div className="ch-muted" style={{ fontSize: 12, marginBottom: 4 }}>建议下一步</div>
          <MarkdownView content={handoff.next_action} />
        </div>
      </div>

      {(candidateOp || handoff.report_id) && (
        <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          {candidateOp && (
            <IdChip
              value={candidateOp}
              label="候选操作"
              onClick={() => onOpenOperation(candidateOp)}
              jumpTitle="查看候选版本生成记录"
            />
          )}
          {handoff.report_id && (
            <IdChip
              value={handoff.report_id}
              label="验证报告"
              onClick={() => nav.openVerification(run.task_id, handoff.report_id!)}
              jumpTitle="跳转到验证报告详情"
            />
          )}
        </div>
      )}

      {candidateOp && hub && task && (
        <HandoffCandidateEnqueue
          run={run}
          candidateOp={candidateOp}
          hub={hub}
          task={task}
          nav={nav}
        />
      )}

      {handoff.findings && handoff.findings.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <strong style={{ fontSize: 12 }}>审查发现 ({handoff.findings.length})</strong>
          {handoff.findings.map((finding, idx) => (
            <div
              key={`${finding.path}:${finding.line}:${idx}`}
              style={{
                padding: "8px 10px",
                borderRadius: "var(--radius-sm)",
                border: "1px solid var(--border-subtle)",
                background: "var(--bg-surface)",
                display: "flex",
                flexDirection: "column",
                gap: 4,
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                <StatusBadge value={finding.severity} />
                <span className="ch-code-inline">{finding.path}:{finding.line}</span>
                <strong style={{ fontSize: 12 }}>{finding.title}</strong>
              </div>
              <MarkdownView content={finding.reason} />
            </div>
          ))}
        </div>
      )}

      {handoff.uncovered && handoff.uncovered.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <strong style={{ fontSize: 12 }}>未覆盖说明 ({handoff.uncovered.length})</strong>
          <ul
            style={{
              margin: 0,
              paddingLeft: 18,
              fontSize: 12,
              color: "var(--text-secondary)",
              display: "flex",
              flexDirection: "column",
              gap: 4,
            }}
          >
            {handoff.uncovered.map((item, idx) => (
              <li key={idx}><MarkdownView content={item} /></li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

export function AgentRunLiveStream({
  generation,
  taskId,
  runId,
  runState,
  nav,
  onTerminal,
  onRefresh,
  initialChunks,
  runDetail,
  promptText,
  handoffSummaryFallback,
  hub,
  task,
}: {
  generation: string | null;
  taskId: string;
  runId: string;
  runState: string;
  nav: AppNavigation;
  onTerminal?: () => void;
  onRefresh?: () => void;
  initialChunks?: AgentRunStreamChunk[];
  runDetail?: AgentRunDetail | null;
  promptText?: string | null;
  handoffSummaryFallback?: string | null;
  hub?: Hub;
  task?: Task;
}) {
  const accRef = useRef<StreamAccumulator | null>(null);
  if (accRef.current === null) {
    accRef.current = createAccumulator(initialChunks);
  }
  const [live, setLive] = useState<LiveSnapshot>(() => snapshotLive(accRef.current!));
  const [liveStatus, setLiveStatus] = useState<AgentRunStreamStatus | null>(null);
  const [phase, setPhase] = useState<"connecting" | "streaming" | "done" | "error">(
    isTerminalState(runState) ? "done" : "connecting",
  );
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [pinnedToBottom, setPinnedToBottom] = useState(true);
  const [thinkingOverrides, setThinkingOverrides] = useState<Record<string, boolean>>({});
  const [expandedTools, setExpandedTools] = useState<Record<string, boolean>>({});

  const scopeKey = `${generation ?? ""}\0${taskId}\0${runId}`;
  const scopeKeyRef = useRef(scopeKey);
  const cursorRef = useRef(accRef.current.maxSeq);
  const subRef = useRef("");
  const doneNotifiedRef = useRef(isTerminalState(runState));
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const rafIdRef = useRef<number | null>(null);
  const dirtyRef = useRef(false);
  const thinkingUserToggledRef = useRef(false);
  const thinkingAutoOpenedKeyRef = useRef<string | null>(null);
  const onTerminalRef = useRef(onTerminal);
  onTerminalRef.current = onTerminal;
  const scrollAreaRef = useRef<HTMLDivElement | null>(null);

  const cancelPendingRaf = () => {
    if (rafIdRef.current !== null) {
      cancelAnimationFrame(rafIdRef.current);
      rafIdRef.current = null;
    }
  };

  useEffect(() => {
    if (scopeKeyRef.current === scopeKey) return;
    scopeKeyRef.current = scopeKey;
    cancelPendingRaf();
    dirtyRef.current = false;
    const nextAcc = createAccumulator(initialChunks);
    accRef.current = nextAcc;
    cursorRef.current = nextAcc.maxSeq;
    doneNotifiedRef.current = isTerminalState(runState);
    thinkingUserToggledRef.current = false;
    thinkingAutoOpenedKeyRef.current = null;
    setLive(snapshotLive(nextAcc));
    setLiveStatus(null);
    setErrorCode(null);
    setPinnedToBottom(true);
    setThinkingOverrides({});
    setExpandedTools({});
    setPhase(isTerminalState(runState) ? "done" : "connecting");
  }, [scopeKey]);

  useEffect(() => {
    if (!generation) return;
    let cancelled = false;
    let unlisten: (() => void) | undefined;
    let currentSubId = "";

    const flushLive = () => {
      cancelPendingRaf();
      dirtyRef.current = false;
      if (accRef.current) {
        setLive(snapshotLive(accRef.current));
      }
    };

    const scheduleFlush = () => {
      dirtyRef.current = true;
      if (rafIdRef.current !== null) return;
      rafIdRef.current = requestAnimationFrame(() => {
        rafIdRef.current = null;
        if (cancelled || !dirtyRef.current || !accRef.current) return;
        dirtyRef.current = false;
        setLive(snapshotLive(accRef.current));
      });
    };

    const startSubscription = () => {
      if (cancelled) return;
      const subscriptionId = crypto.randomUUID();
      currentSubId = subscriptionId;
      subRef.current = subscriptionId;
      void invoke("hub_subscribe_agent_run", {
        taskId,
        runId,
        after: cursorRef.current,
        subscriptionId,
        generation,
      }).catch(() => {
        if (cancelled || subRef.current !== subscriptionId) return;
        subRef.current = "";
        setPhase("error");
        setErrorCode("stream_unavailable");
      });
    };

    const handleNotice = (notice: AgentRunStreamNotice) => {
      if (cancelled || notice.subscription_id !== subRef.current) return;
      if (notice.kind === "chunk") {
        const chunk = notice.data as AgentRunStreamChunk;
        if (!chunk || chunk.schema_revision !== "p2-agent-stream-r1" || chunk.run_id !== runId) return;
        setPhase(prev => (prev === "streaming" ? prev : "streaming"));
        setErrorCode(prev => (prev === null ? prev : null));
        if (accRef.current && appendChunk(accRef.current, chunk)) {
          cursorRef.current = Math.max(cursorRef.current, accRef.current.maxSeq);
          scheduleFlush();
        }
      } else if (notice.kind === "status") {
        const st = notice.data as AgentRunStreamStatus;
        if (!st || st.schema_revision !== "p2-agent-stream-r1" || st.run_id !== runId) return;
        cursorRef.current = Math.max(cursorRef.current, st.cursor);
        if (dirtyRef.current) flushLive();
        setLiveStatus(st);
        setPhase(isTerminalState(st.state) ? "done" : "streaming");
        setErrorCode(null);
      } else if (notice.kind === "done") {
        const st = notice.data as AgentRunStreamStatus;
        if (st && st.run_id === runId) {
          cursorRef.current = Math.max(cursorRef.current, st.cursor);
          setLiveStatus(st);
        }
        if (dirtyRef.current) flushLive();
        subRef.current = "";
        setPhase("done");
        setErrorCode(null);
        if (!doneNotifiedRef.current) {
          doneNotifiedRef.current = true;
          onTerminalRef.current?.();
        }
      } else if (notice.kind === "end") {
        subRef.current = "";
        if (dirtyRef.current) flushLive();
        if (!doneNotifiedRef.current) {
          startSubscription();
        }
      } else {
        subRef.current = "";
        if (dirtyRef.current) flushLive();
        const code = typeof notice.data === "object" && notice.data !== null && "code" in notice.data
          ? String((notice.data as { code?: unknown }).code ?? notice.kind)
          : notice.kind;
        if ((notice.kind === "offline" || notice.kind === "unavailable") && !doneNotifiedRef.current) {
          clearTimeout(timerRef.current);
          timerRef.current = setTimeout(startSubscription, 1500);
        } else {
          setPhase("error");
          setErrorCode(code);
        }
      }
    };

    void listen<AgentRunStreamNotice>("hub-agent-stream", e => handleNotice(e.payload)).then(stop => {
      if (cancelled) {
        stop();
        return;
      }
      unlisten = stop;
      startSubscription();
    }).catch(() => {
      if (!cancelled) setPhase(isTerminalState(runState) ? "done" : "error");
    });

    return () => {
      cancelled = true;
      const subIdToCancel = currentSubId;
      currentSubId = "";
      subRef.current = "";
      clearTimeout(timerRef.current);
      cancelPendingRaf();
      dirtyRef.current = false;
      unlisten?.();
      if (subIdToCancel) {
        void invoke("hub_unsubscribe_agent_run", { subscriptionId: subIdToCancel }).catch(() => {});
      }
    };
  }, [generation, taskId, runId]);

  const effectiveState = liveStatus?.state ?? runState;
  const isActive = !isTerminalState(effectiveState) && phase !== "done";

  // 把实时流中的工具段与 runDetail.tool_timeline 按 tool_call_id 合并去重，已结束轮次也走同一条对话流
  const mergedSegments = useMemo<FeedSegment[]>(() => {
    const persistedGroups = runDetail ? buildPersistedToolGroups(runDetail.tool_timeline) : [];
    const persistedById = new Map(persistedGroups.map(g => [g.toolCallId, g]));
    const seenToolCallIds = new Set<string>();

    const out: FeedSegment[] = live.segments.map(seg => {
      if (seg.kind !== "tool") return seg;
      if (seg.toolCallId) seenToolCallIds.add(seg.toolCallId);
      const persisted = seg.toolCallId ? persistedById.get(seg.toolCallId) : undefined;
      if (!persisted) return seg;
      const summaries = seg.summaries.slice();
      for (const s of persisted.summaries) pushUniqueSummary(summaries, s);
      return {
        ...seg,
        toolName: seg.toolName || persisted.toolName,
        argumentsSummary: seg.argumentsSummary ?? persisted.argumentsSummary,
        outputSummary: seg.outputSummary ?? persisted.outputSummary,
        durationMs: seg.durationMs ?? persisted.durationMs,
        ok: seg.ok ?? persisted.ok,
        operationId: seg.operationId ?? persisted.operationId,
        summaries,
        completed: seg.completed || persisted.completed,
      };
    });

    for (const group of persistedGroups) {
      if (seenToolCallIds.has(group.toolCallId)) continue;
      out.push({
        kind: "tool",
        key: `persisted:${group.toolCallId}`,
        seq: Number.MAX_SAFE_INTEGER,
        toolCallId: group.toolCallId,
        toolName: group.toolName,
        toolStatus: group.completed
          ? "returned"
          : group.eventKinds.includes("retry")
            ? "retry"
            : TOOL_EVENT_LABELS[group.eventKinds[group.eventKinds.length - 1] ?? "call"],
        argumentsSummary: group.argumentsSummary,
        outputSummary: group.outputSummary,
        durationMs: group.durationMs,
        ok: group.ok,
        operationId: group.operationId,
        summaries: group.summaries,
        completed: group.completed,
      });
    }
    return out;
  }, [live.segments, runDetail]);

  const latestThinkingKey = useMemo(() => {
    for (let i = mergedSegments.length - 1; i >= 0; i -= 1) {
      if (mergedSegments[i].kind === "thinking") return mergedSegments[i].key;
    }
    return null;
  }, [mergedSegments]);

  const latestTextKey = useMemo(() => {
    for (let i = mergedSegments.length - 1; i >= 0; i -= 1) {
      if (mergedSegments[i].kind === "text") return mergedSegments[i].key;
    }
    return null;
  }, [mergedSegments]);

  // 运行中首次出现思考内容且用户未手动切换过时展开一次，之后完全尊重用户手动开关
  useEffect(() => {
    if (
      isActive
      && latestThinkingKey
      && !thinkingUserToggledRef.current
      && thinkingAutoOpenedKeyRef.current === null
    ) {
      thinkingAutoOpenedKeyRef.current = latestThinkingKey;
      setThinkingOverrides(prev => ({ ...prev, [latestThinkingKey]: true }));
    }
  }, [isActive, latestThinkingKey]);

  // 仅在贴底状态自动跟滚，避免用户上滚阅读历史时被拉回底部
  useEffect(() => {
    const el = scrollAreaRef.current;
    if (!el || !pinnedToBottom) return;
    el.scrollTop = el.scrollHeight;
  }, [live.chunkCount, live.outputText.length, live.thinkingText.length, mergedSegments.length, pinnedToBottom]);

  const handleFeedScroll = () => {
    const el = scrollAreaRef.current;
    if (!el) return;
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 28;
    setPinnedToBottom(prev => (prev === atBottom ? prev : atBottom));
  };

  const scrollToBottom = () => {
    const el = scrollAreaRef.current;
    if (el) el.scrollTop = el.scrollHeight;
    setPinnedToBottom(true);
  };

  const openOperation = (operationId: string) => {
    nav.openOperation(buildOperationJump(operationId, {
      taskId,
      workspaceId: runDetail?.workspace_id ?? undefined,
    }));
  };

  const hasHandoff = Boolean(runDetail?.handoff || handoffSummaryFallback);
  const visibleSegments = mergedSegments.filter(seg => seg.kind !== "request" || (seg.requestSequence ?? 1) > 1);
  const hasConversation = Boolean(promptText || visibleSegments.length > 0 || hasHandoff || live.truncated);
  const toolCount = mergedSegments.filter(seg => seg.kind === "tool").length;

  if (!isActive && !hasConversation && !errorCode) {
    return (
      <div className="ch-live-stream ch-live-stream-empty">
        <span className="ch-muted" style={{ fontSize: 12 }}>
          本轮暂无对话与工具执行记录。
        </span>
      </div>
    );
  }

  return (
    <div className="ch-live-stream">
      <div className="ch-live-head">
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <span className={`ch-live-dot ${isActive ? "active" : phase === "error" ? "error" : "done"}`} />
          <strong style={{ fontSize: 12 }}>
            {isActive ? "对话与执行流（进行中）" : "对话与执行记录"}
          </strong>
          <StatusBadge value={effectiveState} label={effectiveState === "succeeded" ? "本轮结束" : undefined} />
          {live.latestRequest?.model_name && (
            <span className="ch-code-inline">{live.latestRequest.model_name}</span>
          )}
          {live.latestRequest?.reasoning_effort && (
            <span className="ch-code-tag">
              推理：{reasoningEffortLabel(live.latestRequest.reasoning_effort)}
            </span>
          )}
          {live.latestRequest?.service_tier && (
            <span className="ch-code-tag">
              档位：{serviceTierLabel(live.latestRequest.service_tier)}
            </span>
          )}
          {toolCount > 0 && (
            <span className="ch-muted" style={{ fontSize: 12 }}>
              工具调用 {toolCount} 次
            </span>
          )}
          {live.handoffStarted && isActive && (
            <span className="ch-code-tag">正在生成交接结论…</span>
          )}
        </div>
      </div>

      {errorCode && (
        <Callout
          tone="warn"
          action={(onRefresh || onTerminal) ? (
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => (onRefresh ?? onTerminal)?.()}>
              重新加载
            </button>
          ) : undefined}
        >
          实时流连接中断（{explainCode(errorCode).title}），可点击右侧重新加载查看最新进度。
        </Callout>
      )}

      {live.truncated && (
        <Callout
          tone="info"
          action={(onRefresh || onTerminal) ? (
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => (onRefresh ?? onTerminal)?.()}>
              加载完整详情
            </button>
          ) : undefined}
        >
          实时流已达单轮展示上限（4096 条），下方工具记录与模型请求明细会从服务端补齐。
        </Callout>
      )}

      <div className="ch-conv-scroll-wrap">
        <div ref={scrollAreaRef} onScroll={handleFeedScroll} className="ch-conv-scroll-area">
          <div className="ch-conv-feed">
            {promptText && (
              <div className="ch-conv-block prompt">
                <div className="ch-conv-block-head">
                  <strong>本轮指令 / 目标</strong>
                </div>
                <div style={{ fontSize: 13, lineHeight: 1.55, whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                  {promptText}
                </div>
              </div>
            )}

            {visibleSegments.map(seg => {
              if (seg.kind === "request") {
                return (
                  <div
                    key={seg.key}
                    className="ch-muted"
                    style={{
                      display: "flex",
                      alignItems: "center",
                      gap: 8,
                      fontSize: 12,
                      padding: "2px 4px",
                    }}
                  >
                    <span>第 {seg.requestSequence ?? "?"} 次模型请求</span>
                    {seg.modelName && <span className="ch-code-inline">{seg.modelName}</span>}
                    {seg.apiProtocol && <span>{apiProtocolStreamLabel(seg.apiProtocol)}</span>}
                  </div>
                );
              }

              if (seg.kind === "thinking") {
                const open = Boolean(thinkingOverrides[seg.key]);
                const isStreamingThis = isActive && seg.key === latestThinkingKey && !live.outputText;
                return (
                  <div className="ch-disclosure" key={seg.key}>
                    <button
                      type="button"
                      className="ch-live-disclosure-btn"
                      aria-expanded={open}
                      onClick={() => {
                        thinkingUserToggledRef.current = true;
                        setThinkingOverrides(prev => ({ ...prev, [seg.key]: !prev[seg.key] }));
                      }}
                    >
                      <span>思考过程（{seg.text.length} 字）</span>
                      <IconChevronDown
                        size={13}
                        className={`ch-live-disclosure-chevron${open ? " open" : ""}`}
                      />
                    </button>
                    {open && (
                      <div className="ch-disclosure-body">
                        <div className="ch-live-thinking" style={{ fontSize: 12.5, lineHeight: 1.55 }}>
                          <MarkdownView content={seg.text} streaming={isActive && seg.key === latestThinkingKey} />
                          {isStreamingThis && <span className="ch-live-cursor" aria-hidden="true">▍</span>}
                        </div>
                      </div>
                    )}
                  </div>
                );
              }

              if (seg.kind === "tool") {
                return (
                  <ToolCallCard
                    key={seg.key}
                    segment={seg}
                    expanded={Boolean(expandedTools[seg.key])}
                    onToggle={() => setExpandedTools(prev => ({ ...prev, [seg.key]: !prev[seg.key] }))}
                    onOpenOperation={openOperation}
                  />
                );
              }

              const showCursor = isActive && seg.key === latestTextKey;
              return (
                <div className="ch-conv-block reply" key={seg.key}>
                  <div className="ch-conv-block-head">
                    <strong>Agent 回复</strong>
                  </div>
                  <div style={{ fontSize: 13, lineHeight: 1.6 }}>
                    <MarkdownView content={seg.text} streaming={showCursor} />
                    {showCursor && <span className="ch-live-cursor" aria-hidden="true">▍</span>}
                  </div>
                </div>
              );
            })}

            {isActive && visibleSegments.length === 0 && (
              <div className="ch-conv-block reply">
                <span className="ch-live-placeholder">
                  {buildWaitingPlaceholder(live)}
                  <span className="ch-live-cursor" aria-hidden="true">▍</span>
                </span>
              </div>
            )}

            {runDetail?.handoff ? (
              <HandoffConversationBlock
                run={runDetail}
                hub={hub}
                task={task}
                nav={nav}
                onOpenOperation={openOperation}
              />
            ) : handoffSummaryFallback ? (
              <div className="ch-conv-block handoff">
                <div className="ch-conv-block-head">
                  <strong>本轮交接摘要</strong>
                </div>
                <MarkdownView content={handoffSummaryFallback} />
              </div>
            ) : null}
          </div>
        </div>

        {!pinnedToBottom && (isActive || visibleSegments.length > 0) && (
          <button type="button" className="ch-live-scroll-bottom" onClick={scrollToBottom}>
            <IconChevronDown size={13} />
            <span>回到底部</span>
          </button>
        )}
      </div>
    </div>
  );
}
