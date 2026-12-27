import { apiProtocolStreamLabel } from "../../lib/modelOptions";
import { explainCode } from "../../lib/status";
import { useUxMode } from "../../lib/uxMode";
import { IconChevronDown, IconChevronRight } from "../Icons";
import { MarkdownView } from "../MarkdownView";
import { IdChip } from "../Primitives";
import { formatDurationMs, TOOL_STATUS_LABELS, type FeedSegment, type ToolFeedSegment } from "./streamReducer";

export { HandoffConversationBlock } from "./HandoffBlock";

export function PromptBlock({
  isContinuationRound,
  promptHeading,
  resolvedPromptTag,
  promptText,
  humanMessage,
  previousHandoffSummary,
}: {
  isContinuationRound: boolean;
  promptHeading: string;
  resolvedPromptTag: string | null;
  promptText?: string | null;
  humanMessage?: string | null;
  previousHandoffSummary?: string | null;
}) {
  return (
    <div className={`ch-conv-block ${isContinuationRound ? "continuation" : "prompt"}`}>
      <div className="ch-conv-block-head">
        <strong>{promptHeading}</strong>
        <div className="ch-row ch-row-wrap ch-gap-xs">
          {humanMessage && <span className="ch-code-tag">含补充意见</span>}
          {resolvedPromptTag && <span className="ch-code-tag">{resolvedPromptTag}</span>}
        </div>
      </div>
      {promptText && (
        <div className="ch-wrap-anywhere" style={{ fontSize: 13, lineHeight: 1.55, whiteSpace: "pre-wrap" }}>
          {promptText}
        </div>
      )}
      {humanMessage && (
        <div className="ch-conv-continuation-reply">
          <span className="ch-muted">本轮补充意见</span>
          <div className="ch-wrap-anywhere" style={{ fontSize: 13, lineHeight: 1.55, whiteSpace: "pre-wrap" }}>
            {humanMessage}
          </div>
        </div>
      )}
      {previousHandoffSummary && (
        <div className="ch-conv-continuation-prev">
          <span className="ch-muted">上一轮交接摘要</span>
          <div className="ch-secondary ch-wrap-anywhere" style={{ fontSize: 12.5, lineHeight: 1.5, whiteSpace: "pre-wrap" }}>
            {previousHandoffSummary}
          </div>
        </div>
      )}
    </div>
  );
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
  const { isExpert } = useUxMode();
  const failed = segment.ok === false;
  const previewText = segment.argumentsSummary
    ?? (segment.summaries.length > 0 ? explainCode(segment.summaries[0]).title : null);

  const badge = (() => {
    if (segment.ok === true) return <span className="ch-status success">成功</span>;
    if (segment.ok === false) return <span className="ch-status danger">失败</span>;
    if (segment.completed) return <span className="ch-status neutral">已返回</span>;
    const label = TOOL_STATUS_LABELS[segment.toolStatus ?? "executing"] ?? segment.toolStatus ?? "执行中";
    return <span className="ch-status info">{label}</span>;
  })();

  const hasDetailBody = Boolean(
    segment.argumentsSummary || segment.outputSummary || segment.summaries.length > 0 || segment.operationId || segment.toolCallId,
  );

  return (
    <div className={`ch-tool-card ${failed ? "failed" : ""}`}>
      <button type="button" className="ch-tool-card-head" aria-expanded={expanded} onClick={onToggle}>
        <span className="ch-tool-card-main">
          {expanded ? <IconChevronDown size={13} /> : <IconChevronRight size={13} />}
          <span className="ch-code-inline" style={{ fontWeight: 600 }}>{segment.toolName}</span>
          {previewText && <span className="ch-tool-card-args" title={previewText}>{previewText}</span>}
        </span>
        <span className="ch-tool-card-meta">
          {segment.durationMs != null && <span className="ch-muted ch-mono">{formatDurationMs(segment.durationMs)}</span>}
          {badge}
        </span>
      </button>

      {expanded && (
        <div className="ch-tool-card-body">
          {segment.argumentsSummary && (
            <div className="ch-stack-xs">
              <span className="ch-muted">调用参数摘要</span>
              <pre className="ch-tool-output-pre">{segment.argumentsSummary}</pre>
            </div>
          )}
          {segment.outputSummary && (
            <div className="ch-stack-xs">
              <span className="ch-muted">执行输出摘要</span>
              <pre className="ch-tool-output-pre">{segment.outputSummary}</pre>
            </div>
          )}
          {segment.summaries.length > 0 && (
            <div className="ch-stack-xs">
              <span className="ch-muted">执行状态说明</span>
              {segment.summaries.map((item, idx) => {
                const info = explainCode(item);
                return (
                  <div key={`${item}-${idx}`} className="ch-secondary" style={{ lineHeight: 1.45 }}>
                    {info.title}
                    {isExpert && info.title !== item && <> <span className="ch-code-tag">{item}</span></>}
                  </div>
                );
              })}
            </div>
          )}
          {!segment.argumentsSummary && !segment.outputSummary && segment.summaries.length === 0 && (
            <span className="ch-muted">
              {hasDetailBody ? "本次工具调用没有额外的参数或输出摘要。" : "暂无详细记录。"}
            </span>
          )}
          <div className="ch-row ch-row-wrap">
            {isExpert && segment.toolCallId && <IdChip value={segment.toolCallId} label="调用" />}
            {segment.operationId && (
              <IdChip
                value={segment.operationId}
                label="操作"
                onClick={() => onOpenOperation(segment.operationId!)}
                jumpTitle="查看该工具对应的后台操作"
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

export function StreamEventRow({
  segment,
  isActive,
  handoffStarted,
  isLastSegment,
  latestThinkingKey,
  latestTextKey,
  hasOutputText,
  thinkingOpen,
  toolExpanded,
  onToggleThinking,
  onToggleTool,
  onOpenOperation,
}: {
  segment: FeedSegment;
  isActive: boolean;
  handoffStarted: boolean;
  isLastSegment: boolean;
  latestThinkingKey: string | null;
  latestTextKey: string | null;
  hasOutputText: boolean;
  thinkingOpen: boolean;
  toolExpanded: boolean;
  onToggleThinking: (key: string) => void;
  onToggleTool: (key: string) => void;
  onOpenOperation: (operationId: string) => void;
}) {
  if (segment.kind === "retry") {
    const isPendingRetry = isActive && !handoffStarted && isLastSegment;
    const retryText = isPendingRetry
      ? `模型请求遇到问题（${segment.reasonLabel}），${segment.delayMs > 0 ? `${formatDurationMs(segment.delayMs)} 后` : "即将"}进行第 ${segment.attempt}/${segment.maxAttempts} 次重试…`
      : `模型请求遇到问题（${segment.reasonLabel}），已进行第 ${segment.attempt}/${segment.maxAttempts} 次重试${segment.delayMs > 0 ? `（等待 ${formatDurationMs(segment.delayMs)}）` : ""}`;
    return (
      <div className={`ch-conv-retry-banner ${isPendingRetry ? "pending" : "settled"}`} role="status">
        <span className={`ch-conv-retry-dot ${isPendingRetry ? "pending" : ""}`} aria-hidden="true" />
        <span>{retryText}</span>
      </div>
    );
  }

  if (segment.kind === "request") {
    return (
      <div className="ch-row ch-row-wrap ch-muted" style={{ padding: "2px 4px" }}>
        <span>第 {segment.requestSequence ?? "?"} 次模型请求</span>
        {segment.modelName && <span className="ch-code-inline">{segment.modelName}</span>}
        {segment.apiProtocol && <span>{apiProtocolStreamLabel(segment.apiProtocol)}</span>}
      </div>
    );
  }

  if (segment.kind === "thinking") {
    const isStreamingThis = isActive && segment.key === latestThinkingKey && !hasOutputText;
    return (
      <div className="ch-disclosure">
        <button
          type="button"
          className="ch-live-disclosure-btn"
          aria-expanded={thinkingOpen}
          onClick={() => onToggleThinking(segment.key)}
        >
          <span>思考过程（{segment.text.length} 字）</span>
          <IconChevronDown size={13} className={`ch-live-disclosure-chevron${thinkingOpen ? " open" : ""}`} />
        </button>
        {thinkingOpen && (
          <div className="ch-disclosure-body">
            <div className="ch-live-thinking">
              <MarkdownView content={segment.text} streaming={isActive && segment.key === latestThinkingKey} />
              {isStreamingThis && <span className="ch-live-cursor" aria-hidden="true">▍</span>}
            </div>
          </div>
        )}
      </div>
    );
  }

  if (segment.kind === "tool") {
    return (
      <ToolCallCard
        segment={segment}
        expanded={toolExpanded}
        onToggle={() => onToggleTool(segment.key)}
        onOpenOperation={onOpenOperation}
      />
    );
  }

  const showCursor = isActive && segment.key === latestTextKey;
  return (
    <div className="ch-conv-block reply">
      <div className="ch-conv-block-head">
        <strong>Agent 回复</strong>
      </div>
      <div style={{ fontSize: 13, lineHeight: 1.6 }}>
        <MarkdownView content={segment.text} streaming={showCursor} />
        {showCursor && <span className="ch-live-cursor" aria-hidden="true">▍</span>}
      </div>
    </div>
  );
}
