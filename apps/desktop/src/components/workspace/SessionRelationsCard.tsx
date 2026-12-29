import { useEffect, useMemo, useState } from "react";
import { formatLocalTime } from "../../lib/format";
import { useHubTime } from "../../lib/hubTime";
import type { TaskAgentSessionSummary } from "../../types";
import {
  getSessionKindLabel,
  getSessionStateMeta,
  isSessionActiveState,
} from "../agent-conversation";
import {
  IconBot,
  IconChevronRight,
  IconGitBranch,
  IconSearch,
} from "../Icons";

export interface SessionRelationsCardProps {
  taskId: string;
  sessions: readonly TaskAgentSessionSummary[];
  openSubagentIds?: readonly string[];
  activeSubagentId?: string;
  subagentPaneOpen?: boolean;
  onOpenSubagent: (sessionId: string) => void;
  onShowSubagentPane?: () => void;
}

function pickSessionTimestamp(session: TaskAgentSessionSummary, active: boolean): string | null {
  if (active) {
    const runningRun = [...session.runs]
      .reverse()
      .find(r => r.state === "running" || r.state === "queued");
    return runningRun?.started_at ?? runningRun?.created_at ?? session.last_activity_at ?? null;
  }
  const latestRun = session.runs[session.runs.length - 1];
  return session.last_activity_at ?? latestRun?.started_at ?? latestRun?.created_at ?? null;
}

function formatRelativeElapsed(iso: string | null | undefined, nowMs: number): string {
  if (!iso) return "";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return "";
  const diffSec = Math.max(0, Math.floor((nowMs - ms) / 1000));
  if (diffSec < 45) return "刚刚";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${Math.max(1, mins)} 分钟`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) return `${hours} 小时`;
  const days = Math.floor(hours / 24);
  return `${days} 天`;
}

export function SessionRelationsCard({
  taskId,
  sessions,
  openSubagentIds = [],
  activeSubagentId = "",
  subagentPaneOpen = false,
  onOpenSubagent,
  onShowSubagentPane,
}: SessionRelationsCardProps) {
  const now = useHubTime(30_000);
  const [previousExpanded, setPreviousExpanded] = useState(false);

  useEffect(() => {
    setPreviousExpanded(false);
  }, [taskId]);

  const subagentSessions = useMemo(
    () => sessions.filter(
      s => s.session_kind === "subagent_write" || s.session_kind === "subagent_readonly",
    ),
    [sessions],
  );

  const activeSessions = useMemo(
    () => subagentSessions.filter(s => isSessionActiveState(s.state)),
    [subagentSessions],
  );

  const previousSessions = useMemo(
    () => subagentSessions.filter(s => !isSessionActiveState(s.state)),
    [subagentSessions],
  );

  const openIdSet = useMemo(() => new Set(openSubagentIds), [openSubagentIds]);

  if (subagentSessions.length === 0) return null;

  const headingText = activeSessions.length > 0
    ? `会话关系 · ${activeSessions.length} 个运行中`
    : `会话关系 · 共 ${subagentSessions.length} 个`;

  const renderSessionRow = (session: TaskAgentSessionSummary, isPrevious: boolean) => {
    const isWrite = session.session_kind === "subagent_write";
    const kindLabel = getSessionKindLabel(session.session_kind);
    const title = session.title?.trim() || kindLabel;
    const stateMeta = getSessionStateMeta(session.state, session.session_kind);
    const ts = pickSessionTimestamp(session, !isPrevious);
    const elapsed = formatRelativeElapsed(ts, now);
    const isOpen = openIdSet.has(session.session_id);
    const isFocused = subagentPaneOpen && activeSubagentId === session.session_id;
    const timeDetail = ts ? ` · ${formatLocalTime(ts)}` : "";

    return (
      <button
        key={session.session_id}
        type="button"
        className={`ch-rel-row${isPrevious ? " is-previous" : ""}${isFocused ? " is-open" : ""}`}
        title={`${title} · ${kindLabel} · ${stateMeta.label}${timeDetail}`}
        onClick={() => onOpenSubagent(session.session_id)}
      >
        <span className={`ch-rel-icon-badge${isWrite ? " is-write" : " is-readonly"}`} aria-hidden="true">
          {isWrite ? <IconGitBranch size={14} /> : <IconSearch size={14} />}
          <span
            className={`ch-rel-icon-dot ${stateMeta.tone}${stateMeta.pulse ? " pulse" : ""}`}
          />
        </span>

        <span className="ch-rel-title">{title}</span>

        <span className="ch-rel-right">
          {isOpen && <span className="ch-rel-open-tag">{isFocused ? "查看中" : "已打开"}</span>}
          {elapsed && <span className="ch-rel-time">{elapsed}</span>}
        </span>
      </button>
    );
  };

  return (
    <section className="ch-rail-card" aria-label="会话关系">
      <div className="ch-rail-card-head">
        <h2 className="ch-rail-card-title">
          <IconBot size={14} />
          <span>{headingText}</span>
        </h2>
        {!subagentPaneOpen && openSubagentIds.length > 0 && onShowSubagentPane && (
          <button
            type="button"
            className="ch-btn ch-btn-xs ch-btn-ghost"
            onClick={onShowSubagentPane}
          >
            展开侧边栏（{openSubagentIds.length}）
          </button>
        )}
      </div>

      {activeSessions.length > 0 && (
        <div className="ch-rel-list" role="list" aria-label="运行中的子 Agent">
          {activeSessions.map(session => (
            <div key={session.session_id} role="listitem">
              {renderSessionRow(session, false)}
            </div>
          ))}
        </div>
      )}

      {previousSessions.length > 0 && (
        <div className="ch-rel-prev-group">
          <button
            type="button"
            className="ch-rel-prev-toggle"
            aria-expanded={previousExpanded}
            onClick={() => setPreviousExpanded(prev => !prev)}
          >
            <span className="ch-rel-prev-left">
              <IconBot size={14} />
              <span>之前的子 Agent</span>
            </span>
            <span className="ch-rel-prev-right">
              <span className="ch-rel-prev-count">{previousSessions.length}</span>
              <IconChevronRight
                size={14}
                className={`ch-rel-prev-chevron${previousExpanded ? " open" : ""}`}
              />
            </span>
          </button>

          {previousExpanded && (
            <div className="ch-rel-list ch-rel-prev-list" role="list" aria-label="之前的子 Agent">
              {previousSessions.map(session => (
                <div key={session.session_id} role="listitem">
                  {renderSessionRow(session, true)}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
