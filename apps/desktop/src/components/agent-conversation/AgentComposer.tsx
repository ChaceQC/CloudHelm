import { useCallback, useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import { taskPath } from "../../api";
import type {
  AgentSessionInputMode,
  AgentSessionInputView,
  AgentSessionMetrics,
  AgentSessionState,
  ModelConfigCatalogView,
  SessionModelOverride,
  Task,
  TaskAgentPolicySummary,
} from "../../types";
import type { Hub } from "../../useHub";
import { IconClose, IconPlus, IconSend, IconStop } from "../Icons";
import { ActionButton, ErrorNotice } from "../Primitives";
import { ComposerModelPopover } from "./ComposerModelPopover";
import { ComposerQueueStrip } from "./ComposerQueueStrip";
import { isSessionActiveState } from "./sessionFormatters";
import type { ActiveRequestMeta } from "./sessionStreamReducer";

export interface TaskVersionTriple {
  version: number;
  control_revision: number;
  input_validity_revision: number;
}

export interface AgentComposerProps {
  hub: Hub;
  taskId: string;
  sessionId: string;
  sessionState: AgentSessionState;
  versionTriple: TaskVersionTriple;
  pendingInputs: readonly AgentSessionInputView[];
  metrics?: AgentSessionMetrics | null;
  modelCatalog?: ModelConfigCatalogView | null;
  sessionPolicy?: TaskAgentPolicySummary | null;
  currentRequest?: ActiveRequestMeta | null;
  taskTerminal?: boolean;
  readOnly?: boolean;
  readOnlyReason?: string;
  inputAriaLabel?: string;
  focusSignal?: number;
  onAfterWrite?: () => void;
  onNewTask?: () => void;
}

const DRAFT_STORAGE_PREFIX = "cloudhelm:composer-draft:";
const MAX_CONTENT_CHARS = 16384;

function loadDraft(sessionId: string): string {
  if (!sessionId) return "";
  try {
    return sessionStorage.getItem(`${DRAFT_STORAGE_PREFIX}${sessionId}`) ?? "";
  } catch {
    return "";
  }
}

function saveDraft(sessionId: string, value: string): void {
  if (!sessionId) return;
  try {
    const key = `${DRAFT_STORAGE_PREFIX}${sessionId}`;
    if (value) sessionStorage.setItem(key, value);
    else sessionStorage.removeItem(key);
  } catch {
    // 忽略受限存储异常
  }
}

export function AgentComposer({
  hub,
  taskId,
  sessionId,
  sessionState,
  versionTriple,
  pendingInputs,
  metrics,
  modelCatalog,
  sessionPolicy,
  currentRequest,
  taskTerminal = false,
  readOnly = false,
  readOnlyReason,
  inputAriaLabel = "输入发给 Agent 的消息",
  focusSignal,
  onAfterWrite,
  onNewTask,
}: AgentComposerProps) {
  const [draft, setDraft] = useState(() => loadDraft(sessionId));
  const [sendMode, setSendMode] = useState<AgentSessionInputMode>("queue");
  const [interruptStreaming, setInterruptStreaming] = useState(false);
  const [modelOverride, setModelOverride] = useState<SessionModelOverride | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [busyInputId, setBusyInputId] = useState<string | null>(null);
  const [editingInputId, setEditingInputId] = useState<string | null>(null);
  const [editingText, setEditingText] = useState("");
  const [errorCode, setErrorCode] = useState("");
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const latestVersionRef = useRef<{
    taskId: string;
    control: number;
    inputValidity: number;
    version: number;
  }>({
    taskId,
    control: versionTriple.control_revision,
    inputValidity: versionTriple.input_validity_revision,
    version: versionTriple.version,
  });

  const isActive = isSessionActiveState(sessionState);
  const isTerminal = taskTerminal || sessionState === "completed";
  const isReadOnlyMode = isTerminal || readOnly;

  useEffect(() => {
    const prev = latestVersionRef.current;
    if (
      prev.taskId !== taskId
      || prev.control !== versionTriple.control_revision
      || prev.inputValidity !== versionTriple.input_validity_revision
    ) {
      latestVersionRef.current = {
        taskId,
        control: versionTriple.control_revision,
        inputValidity: versionTriple.input_validity_revision,
        version: versionTriple.version,
      };
    } else if (versionTriple.version > prev.version) {
      prev.version = versionTriple.version;
    }
  }, [taskId, versionTriple.version, versionTriple.control_revision, versionTriple.input_validity_revision]);

  useEffect(() => {
    setDraft(loadDraft(sessionId));
    setEditingInputId(null);
    setEditingText("");
    setErrorCode("");
    setStopping(false);
  }, [sessionId]);

  useEffect(() => {
    if (!isActive) setStopping(false);
  }, [isActive]);

  useEffect(() => {
    if (focusSignal && !isReadOnlyMode) textareaRef.current?.focus();
  }, [focusSignal, isReadOnlyMode]);

  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.max(44, Math.min(200, el.scrollHeight))}px`;
  }, [draft, sessionId]);

  const currentVersionTriple = useCallback((): TaskVersionTriple => {
    const cached = latestVersionRef.current;
    const sameGuard = cached.taskId === taskId
      && cached.control === versionTriple.control_revision
      && cached.inputValidity === versionTriple.input_validity_revision;
    return {
      version: sameGuard ? Math.max(versionTriple.version, cached.version) : versionTriple.version,
      control_revision: versionTriple.control_revision,
      input_validity_revision: versionTriple.input_validity_revision,
    };
  }, [taskId, versionTriple]);

  const executeWithVersionRetry = useCallback(async (
    path: string,
    buildExtraBody: () => Record<string, unknown>,
    method: "POST" | "PATCH" | "DELETE",
    lockKey: string,
  ) => {
    let triple = currentVersionTriple();
    for (let attempt = 0; attempt < 3; attempt += 1) {
      const outcome = await hub.command(
        path,
        {
          expected_version: triple.version,
          expected_control_revision: triple.control_revision,
          expected_input_validity_revision: triple.input_validity_revision,
          ...buildExtraBody(),
        },
        method,
        { lockKey, suppressErrorToast: true },
      );
      if (outcome.ok) {
        return outcome;
      }
      if (outcome.error !== "resource_revision_conflict" || attempt >= 2) {
        return outcome;
      }
      try {
        const fresh = await hub.query<Task>(taskPath(taskId));
        if (
          fresh.control_revision !== triple.control_revision
          || fresh.input_validity_revision !== triple.input_validity_revision
          || fresh.version <= triple.version
        ) {
          return outcome;
        }
        triple = {
          version: fresh.version,
          control_revision: fresh.control_revision,
          input_validity_revision: fresh.input_validity_revision,
        };
        latestVersionRef.current = {
          taskId,
          control: fresh.control_revision,
          inputValidity: fresh.input_validity_revision,
          version: fresh.version,
        };
      } catch {
        return outcome;
      }
    }
    return { ok: false, error: "resource_revision_conflict" };
  }, [currentVersionTriple, hub, taskId]);

  const sessionBaseRoute = `/api/tasks/${encodeURIComponent(taskId)}/agent-sessions/${encodeURIComponent(sessionId)}`;
  const sendLockKey = `session:${sessionId}:send`;
  const stopLockKey = `session:${sessionId}:stop`;
  const commandDisabledReason = hub.whyCannot("task.command", sendLockKey);
  const stopDisabledReason = hub.whyCannot("task.command", stopLockKey);

  const updateDraft = (value: string) => {
    setDraft(value);
    saveDraft(sessionId, value);
    if (errorCode) setErrorCode("");
  };

  const switchMode = useCallback((next: AgentSessionInputMode) => {
    setSendMode(next);
    if (next !== "steer") setInterruptStreaming(false);
  }, []);

  const handleSend = useCallback(async () => {
    const trimmed = draft.trim();
    if (!trimmed || submitting || isReadOnlyMode || commandDisabledReason) return;
    setSubmitting(true);
    setErrorCode("");
    const effectiveMode: AgentSessionInputMode = isActive ? sendMode : "queue";
    const extraBody: Record<string, unknown> = {
      content: trimmed,
      mode: effectiveMode,
      interrupt_streaming: effectiveMode === "steer" ? interruptStreaming : false,
    };
    if (modelOverride) extraBody.model_override = modelOverride;
    try {
      const outcome = await executeWithVersionRetry(
        `${sessionBaseRoute}/messages`,
        () => extraBody,
        "POST",
        sendLockKey,
      );
      if (outcome.ok) {
        setDraft("");
        saveDraft(sessionId, "");
        if (effectiveMode === "steer") setInterruptStreaming(false);
        onAfterWrite?.();
      } else if (outcome.error) {
        setErrorCode(outcome.error);
      }
    } finally {
      setSubmitting(false);
    }
  }, [
    draft, submitting, isReadOnlyMode, commandDisabledReason, isActive, sendMode,
    interruptStreaming, modelOverride, executeWithVersionRetry, sessionBaseRoute,
    sendLockKey, sessionId, onAfterWrite,
  ]);

  const handleStop = useCallback(async () => {
    if (!isActive || stopping || stopDisabledReason) return;
    setStopping(true);
    setErrorCode("");
    const outcome = await executeWithVersionRetry(
      `${sessionBaseRoute}/stop`,
      () => ({ reason: "用户手动请求停止当前会话" }),
      "POST",
      stopLockKey,
    );
    if (outcome.ok) {
      onAfterWrite?.();
      const stateVal = outcome.receipt?.result?.state;
      if (stateVal === "stopped" || stateVal === "already_idle") setStopping(false);
    } else {
      setStopping(false);
      if (outcome.error) setErrorCode(outcome.error);
    }
  }, [isActive, stopping, stopDisabledReason, executeWithVersionRetry, sessionBaseRoute, stopLockKey, onAfterWrite]);

  const mutatePending = async (
    item: AgentSessionInputView,
    method: "PATCH" | "DELETE",
    extraBody: Record<string, unknown>,
    lockSuffix: string,
    clearEditOnDone = false,
  ) => {
    if (busyInputId) return;
    setBusyInputId(item.input_id);
    setErrorCode("");
    try {
      const outcome = await executeWithVersionRetry(
        `${sessionBaseRoute}/messages/${encodeURIComponent(item.input_id)}`,
        () => extraBody,
        method,
        `session:${sessionId}:${lockSuffix}:${item.input_id}`,
      );
      if (outcome.ok || outcome.error === "agent_session_input_not_pending") {
        if (clearEditOnDone && editingInputId === item.input_id) setEditingInputId(null);
        onAfterWrite?.();
      }
      if (!outcome.ok && outcome.error) setErrorCode(outcome.error);
    } finally {
      setBusyInputId(null);
    }
  };

  const startEditingPending = useCallback((item: AgentSessionInputView) => {
    setEditingInputId(item.input_id);
    setEditingText(item.content);
    setErrorCode("");
  }, []);

  const handleSavePendingEdit = (item: AgentSessionInputView) => {
    const trimmed = editingText.trim();
    if (!trimmed) return;
    if (trimmed === item.content.trim()) {
      setEditingInputId(null);
      return;
    }
    void mutatePending(item, "PATCH", { content: trimmed }, "patch", true);
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.nativeEvent.isComposing) return;
    if ((e.ctrlKey || e.metaKey) && e.key === ".") {
      if (isActive) { e.preventDefault(); void handleStop(); }
      return;
    }
    if (e.altKey && !e.ctrlKey && !e.metaKey && e.key.toLowerCase() === "s") {
      if (isActive) { e.preventDefault(); switchMode(sendMode === "queue" ? "steer" : "queue"); }
      return;
    }
    if (e.key === "ArrowUp" && !e.shiftKey && !e.altKey && !e.ctrlKey && !e.metaKey) {
      if (draft.trim() === "" && pendingInputs.length > 0) {
        const last = pendingInputs[pendingInputs.length - 1];
        if (last) { e.preventDefault(); startEditingPending(last); }
      }
      return;
    }
    if (e.key === "Enter" && ((e.ctrlKey || e.metaKey) || (!e.shiftKey && !e.altKey))) {
      e.preventDefault();
      void handleSend();
    }
  };

  const submitLabel = isActive ? (sendMode === "steer" ? "发送引导" : "加入队列") : "发送";
  const placeholder = isActive
    ? "输入消息以加入队列，或切换为「引导」立即纠偏…（Alt+S 切换模式，Ctrl+. 停止）"
    : "继续对话、补充需求或提问…（Enter 发送，Shift+Enter 换行）";

  return (
    <div className="ch-composer-wrap">
      <div className="ch-composer-inner">
        {errorCode && (
          <ErrorNotice
            code={errorCode}
            prefix="操作未完成"
            action={(
              <button
                type="button"
                className="ch-btn ch-btn-xs ch-btn-ghost"
                aria-label="关闭错误提示"
                title="关闭错误提示"
                onClick={() => setErrorCode("")}
              >
                <IconClose size={14} />
              </button>
            )}
          />
        )}

        {!isReadOnlyMode && (
          <ComposerQueueStrip
            pendingInputs={pendingInputs}
            maxContentChars={MAX_CONTENT_CHARS}
            editingInputId={editingInputId}
            editingText={editingText}
            busyInputId={busyInputId}
            disabled={Boolean(commandDisabledReason)}
            onChangeEditingText={setEditingText}
            onStartEdit={startEditingPending}
            onCancelEdit={() => setEditingInputId(null)}
            onSaveEdit={handleSavePendingEdit}
            onPromoteToSteer={item => void mutatePending(item, "PATCH", { mode: "steer" }, "steer")}
            onCancelPending={item => void mutatePending(item, "DELETE", {}, "delete", true)}
          />
        )}

        {isReadOnlyMode ? (
          <div className="ch-composer-readonly" role="status">
            <span>
              {readOnlyReason || (isTerminal ? "该任务已收尾，不可继续发送消息。" : "当前会话处于只读状态。")}
            </span>
            {onNewTask && (
              <button type="button" className="ch-btn ch-btn-primary ch-btn-sm" onClick={onNewTask}>
                <IconPlus size={14} />
                <span>新建后续任务</span>
              </button>
            )}
          </div>
        ) : (
          <div className="ch-composer-card">
            <textarea
              ref={textareaRef}
              className="ch-composer-textarea"
              value={draft}
              maxLength={MAX_CONTENT_CHARS}
              placeholder={placeholder}
              aria-label={inputAriaLabel}
              onChange={e => updateDraft(e.target.value)}
              onKeyDown={handleKeyDown}
            />

            <div className="ch-composer-bar">
              <ComposerModelPopover
                modelCatalog={modelCatalog}
                sessionPolicy={sessionPolicy}
                currentRequest={currentRequest}
                override={modelOverride}
                onChangeOverride={setModelOverride}
                metrics={metrics}
                disabled={submitting}
              />

              <div className="ch-composer-bar-right">
                {isActive && (
                  <>
                    {sendMode === "steer" && (
                      <label className="ch-interrupt-check">
                        <input
                          type="checkbox"
                          checked={interruptStreaming}
                          onChange={e => setInterruptStreaming(e.target.checked)}
                        />
                        <span>立即打断输出</span>
                      </label>
                    )}
                    <div className="ch-mode-pill-group" role="tablist" aria-label="运行中消息模式">
                      <button
                        type="button"
                        role="tab"
                        aria-selected={sendMode === "queue"}
                        className={`ch-mode-pill-btn${sendMode === "queue" ? " active" : ""}`}
                        onClick={() => switchMode("queue")}
                      >
                        排队
                      </button>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={sendMode === "steer"}
                        className={`ch-mode-pill-btn${sendMode === "steer" ? " active" : ""}`}
                        onClick={() => switchMode("steer")}
                      >
                        引导
                      </button>
                    </div>
                  </>
                )}

                <ActionButton
                  type="button"
                  variant="primary"
                  size="sm"
                  disabled={submitting || !draft.trim() || Boolean(commandDisabledReason)}
                  disabledReason={commandDisabledReason}
                  onClick={() => void handleSend()}
                >
                  <IconSend size={14} />
                  <span>{submitting ? "发送中…" : submitLabel}</span>
                </ActionButton>

                {isActive && (
                  <button
                    type="button"
                    className="ch-stop-outline-btn"
                    disabled={stopping || Boolean(stopDisabledReason)}
                    title={stopDisabledReason ?? "停止当前会话（Ctrl+.）"}
                    onClick={() => void handleStop()}
                  >
                    <IconStop size={14} />
                    <span>{stopping ? "正在停止…" : "停止"}</span>
                  </button>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
