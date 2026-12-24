import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useEffect, useMemo, useRef, useState } from "react";
import { apiProtocolStreamLabel, reasoningEffortLabel, serviceTierLabel } from "../lib/modelOptions";
import type { AppNavigation } from "../lib/navigation";
import { buildOperationJump } from "../lib/navigation";
import { explainCode } from "../lib/status";
import type { AgentRunStreamChunk, AgentRunStreamNotice, AgentRunStreamStatus } from "../types";
import { IconChevronDown, IconRefresh } from "./Icons";
import { Callout, IdChip, StatusBadge } from "./Primitives";

export interface ReducedAgentStream {
  thinkingText: string;
  outputText: string;
  latestRequest: AgentRunStreamChunk | null;
  steps: AgentRunStreamChunk[];
  truncated: boolean;
  handoffStarted: boolean;
}

const TOOL_STATUS_LABELS: Record<string, string> = {
  streaming: "生成调用参数",
  executing: "执行中",
  returned: "已返回",
  retry: "参数重试",
  deferred: "等待长操作",
};

export function reduceAgentStreamChunks(chunks: readonly AgentRunStreamChunk[]): ReducedAgentStream {
  let thinking = "";
  let output = "";
  let pendingThinkingSep: string | null = null;
  let pendingOutputSep: string | null = null;
  let latestRequest: AgentRunStreamChunk | null = null;
  let truncated = false;
  let handoffStarted = false;
  const steps: AgentRunStreamChunk[] = [];
  for (const chunk of chunks) {
    if (chunk.kind === "thinking_delta" && chunk.text) {
      if (pendingThinkingSep) {
        thinking += pendingThinkingSep;
        pendingThinkingSep = null;
      }
      thinking += chunk.text;
    } else if (chunk.kind === "text_delta" && chunk.text) {
      if (pendingOutputSep) {
        output += pendingOutputSep;
        pendingOutputSep = null;
      }
      output += chunk.text;
    } else if (chunk.kind === "request_started") {
      const seqLabel = `\n\n--- 第 ${chunk.request_sequence ?? "?"} 次流式请求 ---\n`;
      if (thinking.length > 0) pendingThinkingSep = seqLabel;
      if (output.length > 0) pendingOutputSep = seqLabel;
      latestRequest = chunk;
      steps.push(chunk);
    } else if (chunk.kind === "tool_call" || chunk.kind === "tool_result") {
      steps.push(chunk);
    } else if (chunk.kind === "handoff_started") {
      handoffStarted = true;
      steps.push(chunk);
    } else if (chunk.kind === "truncated") {
      truncated = true;
    }
  }
  return { thinkingText: thinking, outputText: output, latestRequest, steps, truncated, handoffStarted };
}

function isTerminalState(state: string | undefined): boolean {
  return state === "succeeded" || state === "failed" || state === "interrupted";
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
}: {
  generation: string | null;
  taskId: string;
  runId: string;
  runState: string;
  nav: AppNavigation;
  onTerminal?: () => void;
  onRefresh?: () => void;
  initialChunks?: AgentRunStreamChunk[];
}) {
  const [chunks, setChunks] = useState<AgentRunStreamChunk[]>(() => initialChunks ?? []);
  const [liveStatus, setLiveStatus] = useState<AgentRunStreamStatus | null>(null);
  const [phase, setPhase] = useState<"connecting" | "streaming" | "done" | "error">(
    isTerminalState(runState) ? "done" : "connecting",
  );
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const cursorRef = useRef(initialChunks?.at(-1)?.seq ?? 0);
  const subRef = useRef("");
  const doneNotifiedRef = useRef(isTerminalState(runState));
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const onTerminalRef = useRef(onTerminal);
  onTerminalRef.current = onTerminal;
  const outputRef = useRef<HTMLPreElement | null>(null);

  useEffect(() => {
    setChunks(initialChunks ?? []);
    setLiveStatus(null);
    setErrorCode(null);
    cursorRef.current = initialChunks?.at(-1)?.seq ?? 0;
    doneNotifiedRef.current = isTerminalState(runState);
    setPhase(isTerminalState(runState) ? "done" : "connecting");
  }, [generation, taskId, runId]);

  useEffect(() => {
    if (!generation) return;
    let cancelled = false;
    let unlisten: (() => void) | undefined;

    const startSubscription = () => {
      if (cancelled) return;
      const subscriptionId = crypto.randomUUID();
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
        setPhase("streaming");
        setErrorCode(null);
        setChunks(prev => {
          if (prev.some(item => item.seq === chunk.seq)) return prev;
          const next = [...prev, chunk].sort((a, b) => a.seq - b.seq);
          cursorRef.current = Math.max(cursorRef.current, next.at(-1)?.seq ?? 0);
          return next;
        });
      } else if (notice.kind === "status") {
        const st = notice.data as AgentRunStreamStatus;
        if (!st || st.schema_revision !== "p2-agent-stream-r1" || st.run_id !== runId) return;
        cursorRef.current = Math.max(cursorRef.current, st.cursor);
        setLiveStatus(st);
        setPhase(isTerminalState(st.state) ? "done" : "streaming");
        setErrorCode(null);
      } else if (notice.kind === "done") {
        const st = notice.data as AgentRunStreamStatus;
        if (st && st.run_id === runId) {
          cursorRef.current = Math.max(cursorRef.current, st.cursor);
          setLiveStatus(st);
        }
        subRef.current = "";
        setPhase("done");
        setErrorCode(null);
        if (!doneNotifiedRef.current) {
          doneNotifiedRef.current = true;
          onTerminalRef.current?.();
        }
      } else if (notice.kind === "end") {
        subRef.current = "";
        if (!doneNotifiedRef.current) {
          startSubscription();
        }
      } else {
        subRef.current = "";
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
      subRef.current = "";
      clearTimeout(timerRef.current);
      unlisten?.();
      void invoke("hub_unsubscribe_agent_run").catch(() => {});
    };
  }, [generation, taskId, runId]);

  const reduced = useMemo(() => reduceAgentStreamChunks(chunks), [chunks]);
  const effectiveState = liveStatus?.state ?? runState;
  const isActive = !isTerminalState(effectiveState) && phase !== "done";

  useEffect(() => {
    if (isActive && outputRef.current) {
      outputRef.current.scrollTop = outputRef.current.scrollHeight;
    }
  }, [reduced.outputText, isActive]);

  const hasContent = Boolean(
    reduced.thinkingText || reduced.outputText || reduced.steps.length > 0 || reduced.truncated,
  );

  if (!isActive && !hasContent && !errorCode) {
    return (
      <div className="ch-live-stream ch-live-stream-empty">
        <span className="ch-muted" style={{ fontSize: 12 }}>
          本轮暂无实时输出记录。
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
            {isActive ? "实时流式输出（进行中）" : "流式展示记录"}
          </strong>
          <StatusBadge value={effectiveState} label={effectiveState === "succeeded" ? "本轮结束" : undefined} />
          {reduced.latestRequest?.model_name && (
            <span className="ch-code-inline">{reduced.latestRequest.model_name}</span>
          )}
          {reduced.latestRequest?.reasoning_effort && (
            <span className="ch-code-tag">
              推理：{reasoningEffortLabel(reduced.latestRequest.reasoning_effort)}
            </span>
          )}
          {reduced.latestRequest?.service_tier && (
            <span className="ch-code-tag">
              档位：{serviceTierLabel(reduced.latestRequest.service_tier)}
            </span>
          )}
          {reduced.handoffStarted && isActive && (
            <span className="ch-code-tag">正在生成结构化交接结论…</span>
          )}
          {(onRefresh || onTerminal) && (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              style={{ marginLeft: "auto" }}
              onClick={() => (onRefresh ?? onTerminal)?.()}
            >
              <IconRefresh size={11} />
              <span>刷新详情</span>
            </button>
          )}
        </div>
      </div>

      {errorCode && (
        <Callout
          tone="warn"
          action={(onRefresh || onTerminal) ? (
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => (onRefresh ?? onTerminal)?.()}>
              刷新详情
            </button>
          ) : undefined}
        >
          实时日志已断开（{explainCode(errorCode).title}），可点击右侧按钮刷新查看最新进度。
        </Callout>
      )}

      {reduced.truncated && (
        <Callout
          tone="info"
          action={(onRefresh || onTerminal) ? (
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => (onRefresh ?? onTerminal)?.()}>
              刷新详情
            </button>
          ) : undefined}
        >
          实时日志已达单轮显示上限（4096 条），可点击右侧「刷新详情」查看最新工具事件与执行结果。
        </Callout>
      )}

      {reduced.thinkingText && (
        <details className="ch-disclosure" open={isActive}>
          <summary>
            <span>实时思考摘要（{reduced.thinkingText.length} 字）</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body">
            <pre className="ch-live-box ch-live-thinking">
              {reduced.thinkingText}
              {isActive && !reduced.outputText && <span className="ch-live-cursor" aria-hidden="true">▍</span>}
            </pre>
          </div>
        </details>
      )}

      {(reduced.outputText || isActive) && (
        <pre ref={outputRef} className="ch-live-box">
          {reduced.outputText || (() => {
            if (reduced.handoffStarted) {
              return "正在流式生成结构化交接结论，完成后将刷新下方交接摘要…";
            }
            const latestStep = reduced.steps.at(-1);
            if (latestStep?.kind === "tool_call") {
              return `正在调用工具 ${latestStep.tool_name ?? "tool"}（${TOOL_STATUS_LABELS[latestStep.tool_status ?? "executing"] ?? "执行中"}）…`;
            }
            if (reduced.thinkingText) {
              return "正在流式思考中，等待可见输出或工具调用…";
            }
            return reduced.latestRequest
              ? `等待第 ${reduced.latestRequest.request_sequence ?? 1} 次流式模型响应首帧…`
              : "等待 Worker 开始流式推进…";
          })()}
          {isActive && <span className="ch-live-cursor" aria-hidden="true">▍</span>}
        </pre>
      )}

      {reduced.steps.length > 0 && (
        <div className="ch-live-steps">
          {reduced.steps.map(step => (
            <div className="ch-live-step-row" key={step.seq}>
              <span className="ch-muted ch-mono" style={{ fontSize: 11 }}>#{step.seq}</span>
              {step.kind === "request_started" && (
                <>
                  <span className="ch-code-tag">第 {step.request_sequence ?? "?"} 次流式请求</span>
                  {step.model_name && <span className="ch-code-inline">{step.model_name}</span>}
                  {step.api_protocol && (
                    <span className="ch-muted" style={{ fontSize: 11 }}>
                      {apiProtocolStreamLabel(step.api_protocol)}
                    </span>
                  )}
                </>
              )}
              {step.kind === "tool_call" && (
                <>
                  <span className="ch-code-inline">{step.tool_name ?? "tool"}</span>
                  <span className="ch-code-tag">{TOOL_STATUS_LABELS[step.tool_status ?? "executing"] ?? step.tool_status}</span>
                </>
              )}
              {step.kind === "tool_result" && (
                <>
                  {step.tool_name && <span className="ch-code-inline">{step.tool_name}</span>}
                  <span className="ch-code-tag">{TOOL_STATUS_LABELS[step.tool_status ?? "returned"] ?? step.tool_status}</span>
                  {step.summary && (
                    <span style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                      {explainCode(step.summary).title}
                    </span>
                  )}
                  {step.operation_id && (
                    <IdChip
                      value={step.operation_id}
                      label="Op"
                      onClick={() => nav.openOperation(buildOperationJump(step.operation_id!, { taskId }))}
                      jumpTitle="前往操作状态查询"
                    />
                  )}
                </>
              )}
              {step.kind === "handoff_started" && (
                <span className="ch-code-tag">开始流式输出结构化交接</span>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
