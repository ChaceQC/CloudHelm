import { createContext, useCallback, useContext, useEffect, useId, useRef, useState } from "react";
import { codeOf } from "../../api";
import { useUxMode } from "../../lib/uxMode";
import type { AgentToolIoView, ProjectOperationDetailView, ToolDisplayKind } from "../../types";
import type { Hub } from "../../useHub";
import {
  IconAlert,
  IconArrowUpRight,
  IconBot,
  IconCheck,
  IconChevronRight,
  IconClose,
  IconCode,
  IconFileCode,
  IconInfo,
  IconRefresh,
  IconSearch,
  IconTerminal,
  IconWrench,
} from "../Icons";
import {
  describeOperationId,
  describeToolAction,
  extractOperationDetailMessage,
  extractOperationIdFromToolItem,
  formatDurationMs,
  formatElapsedSeconds,
  formatOperationShortLabel,
  formatOperationStateLabel,
  isAsyncOperationQueuedState,
  isAsyncOperationTerminalState,
  isQueryableAsyncOperationId,
} from "./sessionFormatters";
import type { ToolCallFeedItem } from "./sessionStreamReducer";
import {
  CodeToolView,
  DiffToolView,
  JsonToolView,
  SearchToolView,
  SubagentToolView,
  TerminalToolView,
} from "./toolRenderers";

export interface ToolCallThreadContextValue {
  hub?: Hub;
  waitingOpOwnerByOpId?: ReadonlyMap<string, string>;
}

export const ToolCallThreadContext = createContext<ToolCallThreadContextValue>({});

export interface ToolCallCardProps {
  item: ToolCallFeedItem;
  hub?: Hub;
  loadToolIo?: (toolCallId: string, options?: { force?: boolean }) => Promise<AgentToolIoView>;
  cachedIo?: AgentToolIoView;
  onSelectSubagent?: (childSessionId: string) => void;
  onOpenOperation?: (operationId: string) => void;
  defaultExpanded?: boolean;
  expandedOverride?: boolean;
  onToggleExpanded?: (key: string, next: boolean) => void;
  compact?: boolean;
}

const WIDE_KINDS = new Set<ToolDisplayKind>(["diff", "terminal", "code", "search"]);
const OPERATION_POLL_INTERVAL_MS = 3000;
const STALLED_QUEUE_THRESHOLD_SECONDS = 90;
const FAILED_OP_STATES = new Set(["failed", "failed_known", "rejected", "conflict"]);
const UNKNOWN_OP_STATES = new Set(["unknown", "needs_reconciliation"]);

function parseIsoMs(raw?: string | null): number | null {
  if (!raw) return null;
  const ts = Date.parse(raw);
  return Number.isFinite(ts) ? ts : null;
}

function DisplayKindIcon({ kind }: { kind: ToolDisplayKind }) {
  if (kind === "diff") return <IconFileCode size={14} />;
  if (kind === "terminal") return <IconTerminal size={14} />;
  if (kind === "code") return <IconCode size={14} />;
  if (kind === "search") return <IconSearch size={14} />;
  if (kind === "subagent") return <IconBot size={14} />;
  return <IconWrench size={14} />;
}

function summarizeArgInline(item: ToolCallFeedItem, io?: AgentToolIoView | null): string {
  const raw = item.argumentsSummary ?? item.summary ?? "";
  if (!raw) {
    const opId = extractOperationIdFromToolItem(item, io);
    return opId ? formatOperationShortLabel(opId) : "";
  }
  const firstLine = raw.split(/\r?\n/)[0]?.trim() ?? "";
  if (firstLine === "agent_operation_waiting") return "等待异步操作完成";
  if (firstLine === "agent_subagent_waiting") return "等待子 Agent 完成";
  const opMatch = /(?:^|[\s,{])operation_id=([^\s]+)/.exec(firstLine);
  if (opMatch) {
    const cleanedOpId = opMatch[1].replace(/^['"`]+|['"`,;)\]}]+$/g, "");
    if (cleanedOpId) return formatOperationShortLabel(cleanedOpId);
  }
  const pathMatch = /(?:^|\s)path=([^\s]+)/.exec(firstLine);
  if (pathMatch) return pathMatch[1];
  const argvMatch = /(?:^|\s)argv=(.+)$/.exec(firstLine);
  if (argvMatch) return argvMatch[1];
  const queryMatch = /(?:^|\s)query=(.+)$/.exec(firstLine);
  if (queryMatch) return queryMatch[1];
  return firstLine;
}

interface AsyncOperationProgressBarProps {
  operationId: string;
  itemCreatedAt?: string | null;
  hub?: Hub;
  onOpenOperation?: (operationId: string) => void;
}

function useAsyncOperationPoll(operationId: string, hub?: Hub) {
  const projectId = hub?.project?.project_id ?? "";
  const canQuery = Boolean(hub && projectId && hub.availableActions.includes("operation.query"));
  const [detail, setDetail] = useState<ProjectOperationDetailView | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const inFlightRef = useRef(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const cancelledRef = useRef(false);
  const hubRef = useRef(hub);
  hubRef.current = hub;

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const pollOnce = useCallback(async (scheduleNext: boolean, manual = false) => {
    const currentHub = hubRef.current;
    if (!canQuery || !currentHub || !projectId || inFlightRef.current) return;
    clearTimer();
    inFlightRef.current = true;
    if (manual) setRefreshing(true);
    let reachedTerminal = false;
    try {
      const route = `/api/projects/${encodeURIComponent(projectId)}/operations/${encodeURIComponent(operationId)}`;
      const res = await currentHub.query<ProjectOperationDetailView>(route);
      if (cancelledRef.current) return;
      setDetail(res);
      reachedTerminal = isAsyncOperationTerminalState(res?.summary?.state);
    } catch {
      // 查询失败静默降级，不中断主界面与不弹窗
    } finally {
      inFlightRef.current = false;
      if (!cancelledRef.current) {
        if (manual) setRefreshing(false);
        if (scheduleNext && !reachedTerminal) {
          timerRef.current = setTimeout(() => {
            void pollOnce(true, false);
          }, OPERATION_POLL_INTERVAL_MS);
        }
      }
    }
  }, [canQuery, projectId, operationId, clearTimer]);

  useEffect(() => {
    cancelledRef.current = false;
    setDetail(null);
    setRefreshing(false);
    inFlightRef.current = false;
    if (canQuery) void pollOnce(true, false);
    return () => {
      cancelledRef.current = true;
      clearTimer();
    };
  }, [canQuery, projectId, operationId, pollOnce, clearTimer]);

  const manualRefresh = useCallback(() => {
    void pollOnce(true, true);
  }, [pollOnce]);

  return { canQuery, detail, refreshing, manualRefresh };
}

function AsyncOperationProgressBar({
  operationId,
  itemCreatedAt,
  hub,
  onOpenOperation,
}: AsyncOperationProgressBarProps) {
  const mountTimeRef = useRef<number>(Date.now());
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const { canQuery, detail, refreshing, manualRefresh } = useAsyncOperationPoll(operationId, hub);

  const rawState = detail?.summary?.state ?? "";
  const normalizedState = rawState.trim().toLowerCase();
  const isTerminal = isAsyncOperationTerminalState(normalizedState);

  useEffect(() => {
    if (isTerminal) return;
    setNowMs(Date.now());
    const id = setInterval(() => {
      setNowMs(Date.now());
    }, 1000);
    return () => clearInterval(id);
  }, [isTerminal, operationId]);

  const startedAtMs = parseIsoMs(detail?.summary?.created_at)
    ?? parseIsoMs(itemCreatedAt)
    ?? mountTimeRef.current;
  const terminalEndMs = isTerminal ? parseIsoMs(detail?.summary?.updated_at) : null;
  const effectiveNowMs = terminalEndMs ?? nowMs;
  const elapsedSeconds = Math.max(0, Math.floor((effectiveNowMs - startedAtMs) / 1000));

  const lastUpdateMs = parseIsoMs(detail?.summary?.updated_at) ?? startedAtMs;
  const stalledSeconds = Math.max(0, Math.floor((effectiveNowMs - lastUpdateMs) / 1000));
  const isQueued = isAsyncOperationQueuedState(normalizedState);
  const isStalled = isQueued && stalledSeconds >= STALLED_QUEUE_THRESHOLD_SECONDS;
  const isFailed = FAILED_OP_STATES.has(normalizedState);
  const isUnknown = UNKNOWN_OP_STATES.has(normalizedState);

  const opName = describeOperationId(operationId);
  const stateMeta = rawState
    ? formatOperationStateLabel(rawState)
    : { label: "等待后台状态", tone: "info" as const };
  const barTone = isFailed ? "danger" : (isUnknown || isStalled) ? "warn" : stateMeta.tone;
  const detailMessage = extractOperationDetailMessage(detail);
  const elapsedPrefix = isTerminal ? "耗时" : (isQueued || !rawState ? "已等待" : "已进行");
  const elapsedLabel = `${elapsedPrefix} ${formatElapsedSeconds(elapsedSeconds)}`;

  const renderStatusIndicator = () => {
    if (isFailed || isUnknown || isStalled) return <IconAlert size={14} />;
    if (barTone === "success") return <IconCheck size={14} />;
    if (isTerminal) return <IconInfo size={14} />;
    return <span className={`ch-conv-dot ${barTone} ch-conv-dot-pulse`} aria-hidden="true" />;
  };

  const problemNotice = (isFailed || isUnknown)
    ? (detailMessage
      ? `后台操作未正常完成（${detailMessage}）`
      : "后台操作未正常完成，可点右侧查看详情")
    : null;

  return (
    <div className={`ch-op-progress is-${barTone}`} role="status" aria-live="polite">
      <div className="ch-op-progress-row">
        <div className="ch-op-progress-main">
          <span className={`ch-op-progress-indicator is-${barTone}`}>
            {renderStatusIndicator()}
          </span>
          <span className="ch-op-progress-title">{opName}</span>
          <span className={`ch-op-progress-badge is-${barTone}`}>{stateMeta.label}</span>
        </div>

        <div className="ch-op-progress-actions">
          <span className="ch-op-progress-elapsed">{elapsedLabel}</span>
          {canQuery && (
            <button
              type="button"
              className={`ch-op-progress-icon-btn${refreshing ? " is-spinning" : ""}`}
              aria-label="刷新操作状态"
              title="刷新操作状态"
              disabled={refreshing}
              onClick={manualRefresh}
            >
              <IconRefresh size={14} />
            </button>
          )}
          {onOpenOperation && (
            <button
              type="button"
              className="ch-op-progress-detail-btn"
              onClick={() => onOpenOperation(operationId)}
            >
              <span>查看详情</span>
              <IconArrowUpRight size={14} />
            </button>
          )}
        </div>
      </div>

      {problemNotice ? (
        <div className={`ch-op-progress-note is-${barTone}`}>{problemNotice}</div>
      ) : (
        <>
          {detailMessage && <div className="ch-op-progress-summary">{detailMessage}</div>}
          {isStalled && (
            <div className="ch-op-progress-note is-warn">
              等待时间较长，可能正在拉取镜像、等待宿主机资源或发生阻塞，可点右侧查看详情
            </div>
          )}
        </>
      )}
    </div>
  );
}

export function ToolCallCard({
  item,
  hub,
  loadToolIo,
  cachedIo,
  onSelectSubagent,
  onOpenOperation,
  defaultExpanded = false,
  expandedOverride,
  onToggleExpanded,
  compact = false,
}: ToolCallCardProps) {
  const { isExpert } = useUxMode();
  const threadCtx = useContext(ToolCallThreadContext);
  const effectiveHub = hub ?? threadCtx.hub;
  const bodyId = useId();
  const [localExpanded, setLocalExpanded] = useState(defaultExpanded);
  const expanded = expandedOverride !== undefined ? expandedOverride : localExpanded;
  const [io, setIo] = useState<AgentToolIoView | null>(cachedIo ?? null);
  const [loadingIo, setLoadingIo] = useState(false);
  const [ioError, setIoError] = useState("");

  useEffect(() => {
    if (cachedIo) setIo(cachedIo);
  }, [cachedIo]);

  const fetchFullIo = useCallback(async (force = false) => {
    if (!loadToolIo || !item.toolCallId) return;
    setLoadingIo(true);
    setIoError("");
    try {
      const data = await loadToolIo(item.toolCallId, { force });
      setIo(data);
    } catch (reason) {
      setIoError(codeOf(reason));
    } finally {
      setLoadingIo(false);
    }
  }, [loadToolIo, item.toolCallId]);

  useEffect(() => {
    if (!expanded || !item.hasFullIo || io || loadingIo || ioError || !loadToolIo) return;
    void fetchFullIo(false);
  }, [expanded, item.hasFullIo, io, loadingIo, ioError, loadToolIo, fetchFullIo]);

  const displayKind = io?.display_kind ?? item.displayKind;
  const isWide = !compact && expanded && WIDE_KINDS.has(displayKind);
  const isRunning = item.toolStatus === "streaming" || item.toolStatus === "executing";
  const isWaiting = isRunning || item.toolStatus === "deferred";
  const effectiveOk = io?.ok ?? item.ok;
  const effectiveDuration = io?.duration_ms ?? item.durationMs;
  const isFailed = !isRunning && effectiveOk === false;
  const actionLabel = describeToolAction(item.toolName, item.action);
  const argPreview = summarizeArgInline(item, io);
  const argTitle = item.argumentsSummary ?? item.summary ?? argPreview;
  const isTruncated = Boolean(io?.truncated || item.truncated);

  const resolvedOperationId = extractOperationIdFromToolItem(item, io);
  const isQueryableOp = isQueryableAsyncOperationId(resolvedOperationId);
  const progressOwnerId = resolvedOperationId
    ? threadCtx.waitingOpOwnerByOpId?.get(resolvedOperationId)
    : undefined;
  const showAsyncProgress = isWaiting
    && isQueryableOp
    && (!progressOwnerId || progressOwnerId === item.toolCallId);

  const renderState = () => {
    if (isRunning) {
      return (
        <span className="ch-tool-state running">
          <span className="ch-conv-dot info ch-conv-dot-pulse" aria-hidden="true" />
          <span>{item.toolStatus === "streaming" ? "生成参数" : "执行中"}</span>
        </span>
      );
    }
    if (item.toolStatus === "retry") {
      return (
        <span className="ch-tool-state warn">
          <IconAlert size={14} />
          <span>重试</span>
        </span>
      );
    }
    if (item.toolStatus === "deferred") {
      return (
        <span className="ch-tool-state neutral">
          <span>等待结果</span>
        </span>
      );
    }
    if (effectiveOk === false) {
      return (
        <span className="ch-tool-state fail">
          <IconClose size={14} />
          <span>失败</span>
        </span>
      );
    }
    return (
      <span className="ch-tool-state ok" aria-label="已完成">
        <IconCheck size={14} />
      </span>
    );
  };

  const renderBody = () => {
    if (displayKind === "diff") return <DiffToolView item={item} io={io} />;
    if (displayKind === "terminal") return <TerminalToolView item={item} io={io} />;
    if (displayKind === "code") return <CodeToolView item={item} io={io} />;
    if (displayKind === "search") return <SearchToolView item={item} io={io} />;
    if (displayKind === "subagent") {
      return <SubagentToolView item={item} io={io} onSelectSubagent={onSelectSubagent} />;
    }
    return <JsonToolView item={item} io={io} />;
  };

  return (
    <div
      data-feed-key={compact ? undefined : item.key}
      className={`ch-tool-card${compact ? " is-compact" : ""}${expanded ? " is-expanded" : ""}${isWide ? " is-wide" : ""}${isFailed ? " is-failed" : ""}`}
    >
      <button
        type="button"
        className="ch-tool-head"
        aria-expanded={expanded}
        aria-controls={bodyId}
        onClick={() => {
          const next = !expanded;
          if (onToggleExpanded) onToggleExpanded(item.key, next);
          else setLocalExpanded(next);
        }}
      >
        <span className="ch-tool-head-left">
          {!compact && <IconChevronRight size={14} className={`ch-tool-chevron${expanded ? " open" : ""}`} />}
          <span className={`ch-tool-kind-icon${displayKind === "terminal" ? " is-terminal" : ""}`}>
            <DisplayKindIcon kind={displayKind} />
          </span>
          <span className="ch-tool-action-label">{actionLabel}</span>
          {argPreview && (
            <span className="ch-tool-arg-preview" title={argTitle}>
              {argPreview}
            </span>
          )}
        </span>
        <span className="ch-tool-head-right">
          {renderState()}
          {effectiveDuration !== null && (
            <span className="ch-tool-duration">{formatDurationMs(effectiveDuration)}</span>
          )}
          {compact && <IconChevronRight size={14} className={`ch-tool-chevron${expanded ? " open" : ""}`} />}
        </span>
      </button>

      {showAsyncProgress && resolvedOperationId && (
        <AsyncOperationProgressBar
          operationId={resolvedOperationId}
          itemCreatedAt={item.createdAt}
          hub={effectiveHub}
          onOpenOperation={onOpenOperation}
        />
      )}

      {expanded && (
        <div id={bodyId} className="ch-tool-body">
          {loadingIo && (
            <div className="ch-tool-loading" aria-label="正在加载完整内容">
              <div className="ch-tool-skeleton-bar" style={{ width: "65%" }} />
              <div className="ch-tool-skeleton-bar" style={{ width: "88%" }} />
            </div>
          )}

          {ioError && (
            <div className="ch-feed-banner warn">
              <span>加载完整内容失败（{ioError}），当前展示脱敏预览。</span>
              <button
                type="button"
                className="ch-btn ch-btn-xs"
                onClick={() => void fetchFullIo(true)}
              >
                <IconRefresh size={14} />
                <span>重试</span>
              </button>
            </div>
          )}

          {renderBody()}

          {isTruncated && (
            <div className="ch-tool-truncated-note">
              <IconAlert size={14} />
              <span>内容超过单侧 62 KiB（63488 字节）上限，已展示脱敏后的主要部分。</span>
            </div>
          )}

          {resolvedOperationId && isQueryableOp && onOpenOperation && (
            <div className="ch-tool-op-foot">
              <span className="ch-tool-op-foot-meta" title={resolvedOperationId}>
                关联操作：{formatOperationShortLabel(resolvedOperationId)}
              </span>
              <button
                type="button"
                className="ch-btn ch-btn-xs"
                onClick={() => onOpenOperation(resolvedOperationId)}
              >
                <span>查看操作详情</span>
                <IconArrowUpRight size={14} />
              </button>
            </div>
          )}

          {isExpert && (
            <div className="ch-tool-expert-foot">
              <span>tool_call_id: {item.toolCallId}</span>
              <span>action: {item.action ?? item.toolName}</span>
              {resolvedOperationId && (
                onOpenOperation ? (
                  <button
                    type="button"
                    className="ch-btn ch-btn-xs ch-btn-ghost"
                    onClick={() => onOpenOperation(resolvedOperationId)}
                  >
                    <span>operation: {resolvedOperationId}</span>
                    <IconArrowUpRight size={14} />
                  </button>
                ) : (
                  <span>operation_id: {resolvedOperationId}</span>
                )
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
