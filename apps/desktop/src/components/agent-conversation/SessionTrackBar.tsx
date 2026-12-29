import { useEffect, useMemo } from "react";
import type { TaskAgentSessionSummary } from "../../types";
import { IconBot, IconCornerDownLeft, IconGitBranch, IconSearch, IconShield } from "../Icons";
import { getSessionKindLabel, getSessionStateMeta } from "./sessionFormatters";

export interface SessionTrackBarProps {
  sessions: readonly TaskAgentSessionSummary[];
  activeSessionId: string;
  onSelectSession: (sessionId: string) => void;
  subagentPaneOpen?: boolean;
  openSubagentCount?: number;
  activeSubagentCount?: number;
  onToggleSubagentPane?: () => void;
  className?: string;
}

function truncateTitle(text: string, maxChars = 18): string {
  const chars = Array.from(text.trim());
  if (chars.length <= maxChars) return text.trim();
  return `${chars.slice(0, maxChars).join("")}…`;
}

function SessionKindIcon({ kind }: { kind: TaskAgentSessionSummary["session_kind"] }) {
  if (kind === "subagent_write") return <IconGitBranch size={14} />;
  if (kind === "subagent_readonly") return <IconSearch size={14} />;
  if (kind === "specialist") return <IconShield size={14} />;
  return <IconBot size={14} />;
}

export function SessionTrackBar({
  sessions,
  activeSessionId,
  onSelectSession,
  subagentPaneOpen = false,
  openSubagentCount = 0,
  activeSubagentCount = 0,
  onToggleSubagentPane,
  className = "",
}: SessionTrackBarProps) {
  const hasSecondaryTrack = useMemo(
    () => sessions.some(item => item.parent_session_id !== null || item.session_kind !== "primary"),
    [sessions],
  );

  const ordered = useMemo(() => {
    const primary: TaskAgentSessionSummary[] = [];
    const rest: TaskAgentSessionSummary[] = [];
    for (const item of sessions) {
      if (item.session_kind === "primary" && item.parent_session_id === null) {
        primary.push(item);
      } else {
        rest.push(item);
      }
    }
    return [...primary, ...rest];
  }, [sessions]);

  const primarySession = ordered[0] ?? null;

  // 支持 Ctrl+Alt+Left / Right 在多轨道间切换
  useEffect(() => {
    if (!hasSecondaryTrack || ordered.length <= 1) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.isComposing || !e.altKey || !(e.ctrlKey || e.metaKey)) return;
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      const idx = ordered.findIndex(item => item.session_id === activeSessionId);
      if (idx < 0) return;
      e.preventDefault();
      const delta = e.key === "ArrowRight" ? 1 : -1;
      const next = ordered[(idx + delta + ordered.length) % ordered.length];
      if (next) onSelectSession(next.session_id);
    };
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [hasSecondaryTrack, ordered, activeSessionId, onSelectSession]);

  if (!hasSecondaryTrack || ordered.length === 0) return null;

  const viewingSecondary = Boolean(primarySession && activeSessionId !== primarySession.session_id);
  const secondaryCount = ordered.filter(item => item.session_id !== primarySession?.session_id).length;
  const subpaneBadgeCount = openSubagentCount > 0 ? openSubagentCount : secondaryCount;
  const subpaneLabel = subagentPaneOpen ? "收起子 Agent 侧边栏" : "展开子 Agent 侧边栏";
  const subpaneTitle = subagentPaneOpen
    ? "收起子 Agent 侧边栏（保留已打开标签）"
    : openSubagentCount > 0
      ? `展开子 Agent 侧边栏（已打开 ${openSubagentCount} 个标签）`
      : `展开子 Agent 侧边栏（共 ${secondaryCount} 个子 Agent）`;

  return (
    <nav className={`ch-track-bar ${className}`.trim()} aria-label="会话轨道切换">
      <div className="ch-track-list" role="tablist" aria-label="主会话与子 Agent 轨道">
        {ordered.map(session => {
          const isActive = session.session_id === activeSessionId;
          const isSubagent = session.session_kind === "subagent_write" || session.session_kind === "subagent_readonly";
          const kindLabel = getSessionKindLabel(session.session_kind);
          const fullTitle = session.title?.trim() || kindLabel;
          const displayTitle = truncateTitle(fullTitle, 18);
          const stateMeta = getSessionStateMeta(session.state, session.session_kind);
          const dotClass = [
            "ch-conv-dot",
            stateMeta.tone,
            stateMeta.pulse ? "ch-conv-dot-pulse" : "",
          ].filter(Boolean).join(" ");

          return (
            <button
              key={session.session_id}
              type="button"
              role="tab"
              aria-selected={isActive}
              className={`ch-track-pill${isActive ? " active" : ""}${isSubagent ? " is-subagent" : ""}`}
              title={`${fullTitle} · ${kindLabel} · ${stateMeta.label}`}
              onClick={() => onSelectSession(session.session_id)}
            >
              <span className={dotClass} aria-hidden="true" />
              <span className="ch-track-icon">
                <SessionKindIcon kind={session.session_kind} />
              </span>
              <span className="ch-track-pill-title">{displayTitle}</span>
            </button>
          );
        })}
      </div>

      {onToggleSubagentPane ? (
        <button
          type="button"
          className={`ch-track-subpane-toggle${subagentPaneOpen ? " active" : ""}`}
          aria-pressed={subagentPaneOpen}
          aria-label={subpaneLabel}
          title={subpaneTitle}
          onClick={onToggleSubagentPane}
        >
          {activeSubagentCount > 0 && (
            <span className="ch-conv-dot subagent ch-conv-dot-pulse" aria-hidden="true" />
          )}
          <IconBot size={14} />
          <span>子 Agent 侧边栏</span>
          {subpaneBadgeCount > 0 && (
            <span className="ch-track-subpane-count">{subpaneBadgeCount}</span>
          )}
        </button>
      ) : viewingSecondary && primarySession ? (
        <button
          type="button"
          className="ch-track-back-btn"
          onClick={() => onSelectSession(primarySession.session_id)}
        >
          <IconCornerDownLeft size={14} />
          <span>返回主会话</span>
        </button>
      ) : null}
    </nav>
  );
}
