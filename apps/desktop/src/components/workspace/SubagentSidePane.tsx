import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  ModelConfigCatalogView,
  Task,
  TaskAgentSessionSummary,
} from "../../types";
import type { Hub } from "../../useHub";
import {
  AgentComposer,
  AgentThreadFeed,
  getSessionKindLabel,
  getSessionStateMeta,
  shortBranchName,
  useAgentSessionThread,
  type SessionStreamMode,
  type TaskVersionTriple,
} from "../agent-conversation";
import {
  IconBot,
  IconCheck,
  IconClose,
  IconGitBranch,
  IconPlus,
  IconSearch,
  IconShield,
} from "../Icons";
import { useBackdropGuard, useFocusTrap, useOverlayLayer } from "../ModalShell";
import { ResizablePane } from "../ResizablePane";

export interface SubagentSidePaneProps {
  hub: Hub;
  task: Task;
  sessions: readonly TaskAgentSessionSummary[];
  openSessionIds: readonly string[];
  activeSessionId: string;
  subagentBranches?: ReadonlyMap<string, string>;
  versionTriple: TaskVersionTriple;
  modelCatalog?: ModelConfigCatalogView | null;
  taskTerminal: boolean;
  hasHumanOwnedLock: boolean;
  open: boolean;
  isOverlay: boolean;
  isTopOverlay?: boolean;
  maxWidth?: number;
  streamMode?: SessionStreamMode;
  composerFocusSignal: number;
  onSelectTab: (sessionId: string) => void;
  onOpenTab: (sessionId: string) => void;
  onCloseTab: (sessionId: string) => void;
  onHidePane: () => void;
  onContinueSubagent: (sessionId: string) => void;
  onStopSubagent?: (sessionId: string) => void;
  stoppingSessionIds?: ReadonlySet<string>;
  onOpenOperation?: (operationId: string) => void;
  onSubagentHint?: () => void;
  onRefreshSummary?: () => void;
}

function getSessionTitle(session: TaskAgentSessionSummary): string {
  return session.title?.trim() || getSessionKindLabel(session.session_kind);
}

function SubagentKindIcon({ kind }: { kind: TaskAgentSessionSummary["session_kind"] }) {
  if (kind === "subagent_write") return <IconGitBranch size={14} />;
  if (kind === "subagent_readonly") return <IconSearch size={14} />;
  if (kind === "specialist") return <IconShield size={14} />;
  return <IconBot size={14} />;
}

export function SubagentSidePane({
  hub,
  task,
  sessions,
  openSessionIds,
  activeSessionId,
  subagentBranches,
  versionTriple,
  modelCatalog,
  taskTerminal,
  hasHumanOwnedLock,
  open,
  isOverlay,
  isTopOverlay = false,
  maxWidth = 560,
  streamMode = "auto",
  composerFocusSignal,
  onSelectTab,
  onOpenTab,
  onCloseTab,
  onHidePane,
  onContinueSubagent,
  onStopSubagent,
  stoppingSessionIds,
  onOpenOperation,
  onSubagentHint,
  onRefreshSummary,
}: SubagentSidePaneProps) {
  const paneRef = useRef<HTMLElement | null>(null);
  const pickerWrapRef = useRef<HTMLDivElement | null>(null);
  const addBtnRef = useRef<HTMLButtonElement | null>(null);
  const [pickerOpen, setPickerOpen] = useState(false);

  const sessionMap = useMemo(
    () => new Map(sessions.map(item => [item.session_id, item])),
    [sessions],
  );

  const openSessions = useMemo(
    () => openSessionIds
      .map(id => sessionMap.get(id))
      .filter((item): item is TaskAgentSessionSummary => Boolean(item)),
    [openSessionIds, sessionMap],
  );

  const activeSession = useMemo(() => {
    if (activeSessionId) {
      const matched = sessionMap.get(activeSessionId);
      if (matched) return matched;
    }
    return openSessions[0] ?? null;
  }, [activeSessionId, sessionMap, openSessions]);

  const candidateSessions = useMemo(
    () => sessions.filter(s => s.parent_session_id !== null || s.session_kind !== "primary"),
    [sessions],
  );

  const openIdSet = useMemo(() => new Set(openSessions.map(s => s.session_id)), [openSessions]);

  const orderedCandidates = useMemo(() => {
    const unopened = candidateSessions.filter(s => !openIdSet.has(s.session_id));
    const opened = candidateSessions.filter(s => openIdSet.has(s.session_id));
    return { unopened, opened };
  }, [candidateSessions, openIdSet]);

  const visible = open && Boolean(activeSession);
  const overlayOpen = isOverlay && visible;
  const layerId = useOverlayLayer(overlayOpen, onHidePane);
  useFocusTrap(overlayOpen, paneRef, layerId);
  const backdrop = useBackdropGuard(onHidePane, overlayOpen);

  const closePickerAndRestoreFocus = useCallback(() => {
    setPickerOpen(false);
    addBtnRef.current?.focus();
  }, []);
  useOverlayLayer(pickerOpen && visible, closePickerAndRestoreFocus);

  useEffect(() => {
    if (!visible) setPickerOpen(false);
  }, [visible, task.task_id]);

  useEffect(() => {
    if (!pickerOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (pickerWrapRef.current && !pickerWrapRef.current.contains(e.target as Node)) {
        setPickerOpen(false);
      }
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [pickerOpen]);

  const thread = useAgentSessionThread({
    hub,
    taskId: task.task_id,
    sessionId: activeSession?.session_id ?? "",
    sessionSummary: activeSession,
    streamMode,
    taskTerminal,
    onSubagentHint,
    onRefreshSummary,
    enabled: visible && Boolean(task.task_id && activeSession?.session_id),
  });

  if (!visible || !activeSession) return null;

  const activeStateMeta = getSessionStateMeta(thread.state.sessionState, activeSession.session_kind);
  const isWriteMode = activeSession.session_kind === "subagent_write";
  const isSpecialist = activeSession.session_kind === "specialist";
  const activeBranch = subagentBranches?.get(activeSession.session_id);
  const writeLockedByHuman = isWriteMode && hasHumanOwnedLock;
  const subSessionCompleted = thread.state.sessionState === "completed";
  const composerReadOnlyReason = writeLockedByHuman
    ? "当前工作区处于人工接管状态，请先完成编辑并交还工作区后再向写代码子 Agent 发送消息。"
    : subSessionCompleted && !taskTerminal
      ? "该子会话已结束，不可继续发送消息。"
      : undefined;

  const renderPickerOption = (session: TaskAgentSessionSummary, alreadyOpen: boolean) => {
    const title = getSessionTitle(session);
    const kindLabel = getSessionKindLabel(session.session_kind);
    const meta = getSessionStateMeta(session.state, session.session_kind);
    return (
      <button
        key={session.session_id}
        type="button"
        role="menuitem"
        className={`ch-subpane-picker-item${alreadyOpen ? " is-opened" : ""}`}
        title={`${title} · ${kindLabel} · ${meta.label}`}
        onClick={() => {
          onOpenTab(session.session_id);
          setPickerOpen(false);
        }}
      >
        <span className="ch-subpane-picker-item-left">
          <span
            className={`ch-conv-dot ${meta.tone}${meta.pulse ? " ch-conv-dot-pulse" : ""}`}
            aria-hidden="true"
          />
          <span className="ch-subpane-picker-icon" aria-hidden="true">
            <SubagentKindIcon kind={session.session_kind} />
          </span>
          <span className="ch-subpane-picker-title">{title}</span>
        </span>
        <span className="ch-subpane-picker-meta">
          {alreadyOpen ? (
            <>
              <IconCheck size={14} />
              <span>已打开</span>
            </>
          ) : (
            <span>{meta.label}</span>
          )}
        </span>
      </button>
    );
  };

  const content = (
    <>
      {/* 顶部工具栏：标题 + 独立的隐藏子 Agent 侧边栏按钮 */}
      <div className="ch-subpane-head">
        <div className="ch-subpane-head-title">
          <IconBot size={14} />
          <span>子 Agent 侧边栏</span>
        </div>

        <div className="ch-subpane-head-actions">
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            data-modal-close="1"
            aria-label="隐藏子 Agent 侧边栏"
            title="隐藏子 Agent 侧边栏（保留已打开标签）"
            onClick={onHidePane}
          >
            <IconClose size={14} />
          </button>
        </div>
      </div>

      {/* 多标签管理条 + 右侧「+」追加下拉 */}
      <div className="ch-subpane-tabbar">
        <div
          className="ch-subpane-tabs"
          role="tablist"
          aria-label="已打开的子 Agent 标签页"
        >
          {openSessions.map(session => {
            const isActive = session.session_id === activeSession.session_id;
            const fullTitle = getSessionTitle(session);
            const kindLabel = getSessionKindLabel(session.session_kind);
            const stateMeta = getSessionStateMeta(
              isActive ? thread.state.sessionState : session.state,
              session.session_kind,
            );

            return (
              <div
                key={session.session_id}
                className={`ch-subpane-tab${isActive ? " active" : ""}`}
              >
                <button
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  className="ch-subpane-tab-btn"
                  title={`${fullTitle} · ${kindLabel} · ${stateMeta.label}`}
                  onClick={() => onSelectTab(session.session_id)}
                >
                  <span
                    className={`ch-conv-dot ${stateMeta.tone}${stateMeta.pulse ? " ch-conv-dot-pulse" : ""}`}
                    aria-hidden="true"
                  />
                  <span className="ch-subpane-tab-title">{fullTitle}</span>
                </button>
                <button
                  type="button"
                  className="ch-subpane-tab-close"
                  aria-label={`关闭标签：${fullTitle}`}
                  title="关闭标签"
                  onClick={e => {
                    e.stopPropagation();
                    onCloseTab(session.session_id);
                  }}
                >
                  <IconClose size={14} />
                </button>
              </div>
            );
          })}
        </div>

        <div className="ch-subpane-add-wrap" ref={pickerWrapRef}>
          <button
            ref={addBtnRef}
            type="button"
            className={`ch-subpane-add-btn${pickerOpen ? " active" : ""}`}
            aria-label="添加子 Agent 标签"
            aria-expanded={pickerOpen}
            aria-haspopup="menu"
            title="选择其他子 Agent 添加到标签页"
            disabled={candidateSessions.length === 0}
            onClick={() => setPickerOpen(prev => !prev)}
          >
            <IconPlus size={14} />
          </button>

          {pickerOpen && (
            <div
              className="ch-subpane-picker"
              role="menu"
              aria-label="选择要打开的子 Agent"
            >
              <div className="ch-subpane-picker-list">
                {orderedCandidates.unopened.length > 0 ? (
                  <>
                    <div className="ch-subpane-picker-section">可添加的子 Agent</div>
                    {orderedCandidates.unopened.map(s => renderPickerOption(s, false))}
                  </>
                ) : (
                  <div className="ch-subpane-picker-empty">该任务下的子 Agent 均已打开</div>
                )}

                {orderedCandidates.opened.length > 0 && (
                  <>
                    <div className="ch-subpane-picker-section">已在标签页中</div>
                    {orderedCandidates.opened.map(s => renderPickerOption(s, true))}
                  </>
                )}
              </div>
            </div>
          )}
        </div>
      </div>

      {/* 隶属来源条 */}
      <div className="ch-subpane-origin" aria-label="子 Agent 隶属信息">
        <span className="ch-subpane-origin-task" title={`隶属于 · ${task.title || task.declaration.title}`}>
          <span className="ch-subpane-origin-label">隶属于 · </span>
          <span className="ch-subpane-origin-name">{task.title || task.declaration.title}</span>
        </span>

        <div className="ch-subpane-origin-meta">
          <span className="ch-subagent-mode-pill">
            <SubagentKindIcon kind={activeSession.session_kind} />
            <span>{isWriteMode ? "隔离写" : isSpecialist ? "专员" : "只读"}</span>
            {isWriteMode && activeBranch && (
              <span className="ch-mono">· {shortBranchName(activeBranch)}</span>
            )}
          </span>

          <span className={`ch-status ${activeStateMeta.tone}`}>
            <span
              className={`ch-conv-dot ${activeStateMeta.tone}${activeStateMeta.pulse ? " ch-conv-dot-pulse" : ""}`}
              aria-hidden="true"
            />
            <span>{activeStateMeta.label}</span>
          </span>
        </div>
      </div>

      {/* 子会话完整实时对话流与输入框 */}
      <div className="ch-subpane-body">
        <AgentThreadFeed
          state={thread.state}
          hub={hub}
          loading={thread.loading}
          loadingOlder={thread.loadingOlder}
          timelineError={thread.timelineError}
          olderError={thread.olderError}
          streamConnection={thread.streamConnection}
          streamErrorCode={thread.streamErrorCode}
          sessions={sessions}
          loadToolIo={thread.loadToolIo}
          getCachedToolIo={thread.getCachedToolIo}
          onOpenSession={onOpenTab}
          onContinueSession={onContinueSubagent}
          onStopSubagent={onStopSubagent}
          stoppingSessionIds={stoppingSessionIds}
          canStopSubagent={hub.can("task.command")}
          onOpenOperation={onOpenOperation}
          onReloadTimeline={() => { void thread.reloadTimeline(); }}
          onLoadOlder={() => { void thread.loadOlderTimeline(); }}
          onReconnect={thread.reconnectNow}
        />

        <AgentComposer
          hub={hub}
          taskId={task.task_id}
          sessionId={activeSession.session_id}
          sessionState={thread.state.sessionState}
          versionTriple={versionTriple}
          pendingInputs={thread.state.pendingInputs}
          metrics={thread.state.metrics}
          modelCatalog={modelCatalog}
          sessionPolicy={activeSession.policy ?? null}
          currentRequest={thread.state.currentRequest}
          taskTerminal={taskTerminal}
          readOnly={writeLockedByHuman}
          readOnlyReason={composerReadOnlyReason}
          inputAriaLabel="输入发给子 Agent 的消息"
          focusSignal={composerFocusSignal}
          onAfterWrite={onRefreshSummary}
        />
      </div>
    </>
  );

  if (isOverlay) {
    return (
      <>
        <div
          className={`ch-ws-overlay-backdrop${isTopOverlay ? " is-top-overlay" : ""}`}
          aria-hidden="true"
          onMouseDown={backdrop.onMouseDown}
          onMouseUp={backdrop.onMouseUp}
        />
        <aside
          ref={paneRef}
          tabIndex={-1}
          className={`ch-ws-rail ch-subpane is-overlay${isTopOverlay ? " is-top-overlay" : ""}`}
          aria-label="子 Agent 侧边栏"
        >
          {content}
        </aside>
      </>
    );
  }

  return (
    <ResizablePane
      as="aside"
      className="ch-ws-rail ch-subpane"
      ariaLabel="子 Agent 侧边栏"
      storageKey="cloudhelm-subagent-pane-width"
      defaultWidth={440}
      minWidth={340}
      maxWidth={maxWidth}
      side="left"
    >
      {content}
    </ResizablePane>
  );
}
