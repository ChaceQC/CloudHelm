import { useMemo } from "react";
import type { AgentRunDetail } from "../../hub-contract.generated";
import type { AppNavigation } from "../../lib/navigation";
import { buildOperationJump } from "../../lib/navigation";
import { explainCode } from "../../lib/status";
import type { AgentRunStreamChunk, Task } from "../../types";
import type { Hub } from "../../useHub";
import { IconChevronDown } from "../Icons";
import { MarkdownView } from "../MarkdownView";
import { Callout } from "../Primitives";
import { RunToolbarAndStats } from "./RunToolbarAndStats";
import { HandoffConversationBlock, PromptBlock, StreamEventRow } from "./StreamEventRow";
import { buildWaitingPlaceholder } from "./streamReducer";
import { useAgentRunStream } from "./useAgentRunStream";

export interface AgentRunLiveStreamProps {
  generation: string | null;
  taskId: string;
  runId: string;
  runState: string;
  roundNumber?: number | null;
  nav: AppNavigation;
  onTerminal?: () => void;
  onRefresh?: () => void;
  initialChunks?: AgentRunStreamChunk[];
  runDetail?: AgentRunDetail | null;
  promptText?: string | null;
  promptHeading?: string | null;
  promptTag?: string | null;
  promptKind?: "prompt" | "continuation";
  humanMessage?: string | null;
  previousHandoffSummary?: string | null;
  handoffSummaryFallback?: string | null;
  hub?: Hub;
  task?: Task;
}

export function AgentRunLiveStream({
  generation,
  taskId,
  runId,
  runState,
  roundNumber,
  nav,
  onTerminal,
  onRefresh,
  initialChunks,
  runDetail,
  promptText,
  promptHeading: promptHeadingProp,
  promptTag,
  promptKind,
  humanMessage,
  previousHandoffSummary,
  handoffSummaryFallback,
  hub,
  task,
}: AgentRunLiveStreamProps) {
  const stream = useAgentRunStream({
    generation,
    taskId,
    runId,
    runState,
    initialChunks,
    runDetail,
    onTerminal,
  });

  const openOperation = (operationId: string) => {
    nav.openOperation(buildOperationJump(operationId, {
      taskId,
      workspaceId: runDetail?.workspace_id ?? undefined,
    }));
  };

  const isContinuationRound = promptKind ? promptKind === "continuation" : (roundNumber ?? 1) > 1;
  const promptHeading = promptHeadingProp
    ?? (isContinuationRound
      ? `第 ${roundNumber} 轮 · 续跑上下文`
      : roundNumber === 1
        ? "首轮任务指令"
        : "本轮指令 / 目标");
  const resolvedPromptTag = promptTag !== undefined
    ? promptTag
    : isContinuationRound ? "沿用原会话" : null;

  const hasHandoff = Boolean(runDetail?.handoff || handoffSummaryFallback);
  const lastMergedSegment = stream.mergedSegments.at(-1) ?? null;
  const hasPromptBlock = Boolean(promptText || humanMessage || previousHandoffSummary);
  const hasConversation = Boolean(
    hasPromptBlock || stream.visibleSegments.length > 0 || hasHandoff || stream.live.truncated,
  );
  const reloadHandler = onRefresh ?? onTerminal;

  const trailingWaitText = useMemo(() => {
    if (!stream.isActive || stream.visibleSegments.length === 0) return null;
    if (stream.live.handoffStarted && !runDetail?.handoff) {
      return "正在生成交接结论，完成后将更新下方交接卡片…";
    }
    if (lastMergedSegment?.kind === "request") {
      const seq = lastMergedSegment.requestSequence ?? stream.live.latestRequest?.request_sequence ?? 1;
      return `等待第 ${seq} 次模型响应…`;
    }
    return null;
  }, [
    stream.isActive,
    stream.visibleSegments.length,
    stream.live.handoffStarted,
    stream.live.latestRequest?.request_sequence,
    runDetail?.handoff,
    lastMergedSegment,
  ]);

  if (!stream.isActive && !hasConversation && !stream.errorCode) {
    return (
      <div className="ch-live-stream ch-live-stream-empty">
        <span className="ch-muted">本轮暂无对话与工具执行记录。</span>
      </div>
    );
  }

  return (
    <div className="ch-live-stream">
      <RunToolbarAndStats
        isActive={stream.isActive}
        streamState={stream.streamState}
        effectiveState={stream.effectiveState}
        latestRequest={stream.live.latestRequest}
        handoffStarted={stream.live.handoffStarted}
        stats={stream.stats}
        filterKind={stream.filterKind}
        onFilterChange={stream.setFilterKind}
        onReload={reloadHandler}
      />

      {stream.errorCode && (
        <Callout
          tone="warn"
          action={reloadHandler ? (
            <button type="button" className="ch-btn ch-btn-sm" onClick={reloadHandler}>
              重新加载
            </button>
          ) : undefined}
        >
          实时流连接中断（{explainCode(stream.errorCode).title}），可点击右侧重新加载查看最新进度。
        </Callout>
      )}

      {stream.live.truncated && (
        <Callout
          tone="info"
          action={reloadHandler ? (
            <button type="button" className="ch-btn ch-btn-sm" onClick={reloadHandler}>
              加载完整详情
            </button>
          ) : undefined}
        >
          实时流已达单轮展示上限（4096 条），下方工具记录与模型请求明细会从服务端补齐。
        </Callout>
      )}

      <div className="ch-conv-scroll-wrap">
        <div ref={stream.scrollAreaRef} onScroll={stream.handleFeedScroll} className="ch-conv-scroll-area">
          <div className="ch-conv-feed">
            {hasPromptBlock && stream.filterKind === "all" && (
              <PromptBlock
                isContinuationRound={isContinuationRound}
                promptHeading={promptHeading}
                resolvedPromptTag={resolvedPromptTag}
                promptText={promptText}
                humanMessage={humanMessage}
                previousHandoffSummary={previousHandoffSummary}
              />
            )}

            {stream.filteredSegments.map(seg => (
              <StreamEventRow
                key={seg.key}
                segment={seg}
                isActive={stream.isActive}
                handoffStarted={stream.live.handoffStarted}
                isLastSegment={seg.key === lastMergedSegment?.key}
                latestThinkingKey={stream.latestThinkingKey}
                latestTextKey={stream.latestTextKey}
                hasOutputText={Boolean(stream.live.outputText)}
                thinkingOpen={Boolean(stream.thinkingOverrides[seg.key])}
                toolExpanded={Boolean(stream.expandedTools[seg.key])}
                onToggleThinking={stream.toggleThinking}
                onToggleTool={stream.toggleTool}
                onOpenOperation={openOperation}
              />
            ))}

            {stream.filterKind !== "all" && stream.filteredSegments.length === 0 && (
              <div className="ch-card-subtle">
                <span className="ch-muted">当前筛选条件下暂无对应记录。</span>
              </div>
            )}

            {stream.isActive && stream.visibleSegments.length === 0 && (
              <div className="ch-conv-block reply">
                <span className="ch-live-placeholder">
                  {buildWaitingPlaceholder(stream.live, isContinuationRound)}
                  <span className="ch-live-cursor" aria-hidden="true">▍</span>
                </span>
              </div>
            )}

            {trailingWaitText && stream.filterKind === "all" && (
              <div className="ch-conv-block reply">
                <span className="ch-live-placeholder">
                  {trailingWaitText}
                  <span className="ch-live-cursor" aria-hidden="true">▍</span>
                </span>
              </div>
            )}

            {stream.filterKind === "all" && (
              runDetail?.handoff ? (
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
              ) : null
            )}
          </div>
        </div>

        {!stream.pinnedToBottom && (stream.isActive || stream.filteredSegments.length > 0) && (
          <button type="button" className="ch-live-scroll-bottom" onClick={stream.scrollToBottom}>
            <IconChevronDown size={13} />
            <span>回到底部</span>
          </button>
        )}
      </div>
    </div>
  );
}
