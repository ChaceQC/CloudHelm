import { useState } from "react";
import type { TaskAgentSessionSummary } from "../../types";
import { ConfirmDialog } from "../ConfirmDialog";
import { IconAlert, IconArrowUpRight, IconGitBranch, IconSearch, IconStop } from "../Icons";
import { MarkdownView } from "../MarkdownView";
import { TimeText } from "../Primitives";
import { getSessionKindLabel, getSessionStateMeta, isSessionActiveState } from "./sessionFormatters";
import type { SubagentEventFeedItem } from "./sessionStreamReducer";

export interface SubagentCardProps {
  item: SubagentEventFeedItem;
  sessionSummary?: TaskAgentSessionSummary | null;
  onOpenSession: (sessionId: string) => void;
  onContinueSession: (sessionId: string) => void;
  onStopSession?: (sessionId: string) => Promise<void> | void;
  stopping?: boolean;
  canStop?: boolean;
}

export function SubagentCard({
  item,
  sessionSummary,
  onOpenSession,
  onContinueSession,
  onStopSession,
  stopping = false,
  canStop = true,
}: SubagentCardProps) {
  const [confirmStopOpen, setConfirmStopOpen] = useState(false);

  const sessionId = item.childSessionId || sessionSummary?.session_id || "";
  const effectiveState = sessionSummary?.state ?? item.state ?? "running";
  const isWriteMode =
    item.accessMode === "write_isolated"
    || sessionSummary?.session_kind === "subagent_write";
  const effectiveKind = sessionSummary?.session_kind ?? (isWriteMode ? "subagent_write" : "subagent_readonly");
  const stateMeta = getSessionStateMeta(effectiveState, effectiveKind);
  const active = isSessionActiveState(effectiveState);
  const title = sessionSummary?.title?.trim()
    || item.title?.trim()
    || (sessionSummary ? getSessionKindLabel(sessionSummary.session_kind) : "子 Agent");
  const lastActivityAt = sessionSummary?.last_activity_at ?? item.createdAt;
  const shortCommit = item.integratedCommit ? item.integratedCommit.slice(0, 7) : null;

  const handleConfirmStop = async () => {
    if (!sessionId || !onStopSession) return;
    setConfirmStopOpen(false);
    await onStopSession(sessionId);
  };

  return (
    <article data-feed-key={item.key} className="ch-subagent-card" aria-label={`子 Agent ${title}`}>
      <div className="ch-subagent-head">
        <div className="ch-subagent-title-wrap">
          <h4 className="ch-subagent-title">{title}</h4>
          <span className="ch-subagent-mode-pill">
            {isWriteMode ? <IconGitBranch size={14} /> : <IconSearch size={14} />}
            <span>{isWriteMode ? "隔离写" : "只读"}</span>
            {isWriteMode && item.branch && (
              <span className="ch-mono">· {item.branch}</span>
            )}
          </span>
        </div>

        <span className={`ch-status ${stateMeta.tone}`}>
          <span className={`ch-conv-dot ${stateMeta.tone}${stateMeta.pulse ? " ch-conv-dot-pulse" : ""}`} />
          <span>{stateMeta.label}</span>
        </span>
      </div>

      {active && (
        <div className="ch-row-between" style={{ fontSize: "var(--text-xs)", color: "var(--text-muted)" }}>
          <span>正在子会话中执行</span>
          <span>最近活动：<TimeText value={lastActivityAt} relativeOnly /></span>
        </div>
      )}

      {item.summary && (
        <div className="ch-subagent-summary">
          <MarkdownView content={item.summary} />
        </div>
      )}

      {item.reason && !item.summary && (
        <div className="ch-muted">{item.reason}</div>
      )}

      {(item.changedFiles.length > 0 || shortCommit) && (
        <div className="ch-stack-xs">
          <div className="ch-row" style={{ fontSize: "var(--text-xs)", color: "var(--text-muted)" }}>
            <span>已合并改动（{item.changedFiles.length} 个文件）</span>
            {shortCommit && <span className="ch-code-tag">{shortCommit}</span>}
          </div>
          {item.changedFiles.length > 0 && (
            <div className="ch-subagent-files">
              {item.changedFiles.map(path => (
                <span key={path} className="ch-subagent-file-chip">{path}</span>
              ))}
            </div>
          )}
        </div>
      )}

      {item.conflicts.length > 0 && (
        <div className="ch-subagent-conflict" role="alert">
          <div className="ch-row" style={{ gap: 6, fontWeight: 600 }}>
            <IconAlert size={14} />
            <span>合并存在 {item.conflicts.length} 处文件冲突，需继续处理</span>
          </div>
          <div className="ch-subagent-files">
            {item.conflicts.map(conflict => (
              <span key={conflict.path} className="ch-subagent-file-chip">{conflict.path}</span>
            ))}
          </div>
        </div>
      )}

      {sessionId && (
        <div className="ch-subagent-foot">
          <div className="ch-btn-group">
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => onOpenSession(sessionId)}
            >
              <span>查看完整对话</span>
              <IconArrowUpRight size={14} />
            </button>
            {effectiveState !== "completed" && (
              <button
                type="button"
                className="ch-btn ch-btn-sm ch-btn-ghost"
                onClick={() => onContinueSession(sessionId)}
              >
                继续发消息
              </button>
            )}
          </div>

          {active && onStopSession && (
            <button
              type="button"
              className="ch-btn ch-btn-sm ch-btn-danger"
              disabled={!canStop || stopping}
              onClick={() => setConfirmStopOpen(true)}
            >
              <IconStop size={14} />
              <span>{stopping ? "正在停止…" : "停止子会话"}</span>
            </button>
          )}
        </div>
      )}

      <ConfirmDialog
        open={confirmStopOpen}
        title="停止子会话"
        description={`确认停止子 Agent「${title}」吗？正在执行的步骤会安全停止，已保存的改动不会自动丢弃。`}
        confirmLabel="确认停止"
        danger
        busy={stopping}
        onConfirm={() => void handleConfirmStop()}
        onCancel={() => setConfirmStopOpen(false)}
      />
    </article>
  );
}
