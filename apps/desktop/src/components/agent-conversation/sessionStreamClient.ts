import { invoke, isTauri } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { codeOf } from "../../api";
import type {
  AgentSessionStreamFrame,
  AgentSessionStreamNotice,
  AgentSessionStreamStatus,
} from "../../types";
import { isSessionActiveState } from "./sessionFormatters";
import type { SessionThreadState } from "./sessionThreadTypes";

export type SessionStreamConnection =
  | "idle"
  | "connecting"
  | "streaming"
  | "reconnecting"
  | "polling"
  | "done"
  | "revoked"
  | "error";

const BACKOFF_DELAYS_MS = [1500, 3000, 6000];
const BROWSER_POLL_MS = 2500;

function isBufferedFrame(frame: AgentSessionStreamFrame): boolean {
  return frame.kind === "thinking_delta" || frame.kind === "text_delta" || frame.kind === "metrics";
}

function noticeErrorCode(notice: AgentSessionStreamNotice): string {
  if (notice.data && typeof notice.data === "object" && "code" in notice.data) {
    const raw = (notice.data as { code?: unknown }).code;
    if (typeof raw === "string" && raw) return raw;
  }
  return notice.kind;
}

export type SessionStreamMode = "auto" | "polling";

export interface ConnectSessionStreamParams {
  generation: string;
  taskId: string;
  sessionId: string;
  streamMode?: SessionStreamMode;
  getState: () => SessionThreadState;
  onBufferedFrame: (frame: AgentSessionStreamFrame) => void;
  onImmediateFrame: (frame: AgentSessionStreamFrame) => void;
  onFlushBuffer: () => void;
  onStatus: (status: AgentSessionStreamStatus) => void;
  onDone: (status: AgentSessionStreamStatus | null) => void;
  onSubagentHint: () => void;
  onIncrementalTimeline: () => void;
  onReloadTimeline: () => void;
  onRefreshSummary: () => void;
  onConnectionChange: (conn: SessionStreamConnection) => void;
  onErrorCodeChange: (code: string | null) => void;
}

export interface SessionStreamHandle {
  reconnectNow: () => void;
  dispose: () => void;
}

export function connectSessionStream(params: ConnectSessionStreamParams): SessionStreamHandle {
  const nativeStreamSupported = params.streamMode !== "polling"
    && (typeof isTauri === "function" ? isTauri() : true);
  if (!nativeStreamSupported) {
    params.onConnectionChange("polling");
    params.onErrorCodeChange(null);
    const timer = setInterval(() => {
      if (isSessionActiveState(params.getState().sessionState)) {
        params.onIncrementalTimeline();
        params.onRefreshSummary();
      }
    }, BROWSER_POLL_MS);
    return {
      reconnectNow: () => {
        params.onIncrementalTimeline();
        params.onRefreshSummary();
      },
      dispose: () => clearInterval(timer),
    };
  }

  let cancelled = false;
  let unlisten: (() => void) | undefined;
  let currentSubId = "";
  let retryTimer: ReturnType<typeof setTimeout> | undefined;
  let retryAttempt = 0;

  const clearRetryTimer = () => {
    if (retryTimer !== undefined) {
      clearTimeout(retryTimer);
      retryTimer = undefined;
    }
  };

  const scheduleReconnect = (code: string) => {
    params.onErrorCodeChange(code);
    params.onConnectionChange("reconnecting");
    const delay = BACKOFF_DELAYS_MS[Math.min(retryAttempt, BACKOFF_DELAYS_MS.length - 1)];
    retryAttempt += 1;
    retryTimer = setTimeout(startSubscription, delay);
  };

  const startSubscription = () => {
    if (cancelled) return;
    clearRetryTimer();
    const subscriptionId = crypto.randomUUID();
    currentSubId = subscriptionId;
    params.onConnectionChange(retryAttempt > 0 ? "reconnecting" : "connecting");
    void invoke("hub_subscribe_agent_session", {
      taskId: params.taskId,
      sessionId: params.sessionId,
      after: params.getState().cursor,
      subscriptionId,
      generation: params.generation,
    }).catch(reason => {
      if (cancelled || currentSubId !== subscriptionId) return;
      currentSubId = "";
      scheduleReconnect(codeOf(reason));
    });
  };

  const handleNotice = (notice: AgentSessionStreamNotice) => {
    if (cancelled || notice.subscription_id !== currentSubId) return;

    if (notice.kind === "chunk") {
      const frame = notice.data as AgentSessionStreamFrame;
      if (!frame || frame.schema_revision !== "agent-session-stream-r1" || frame.session_id !== params.sessionId) return;
      retryAttempt = 0;
      params.onConnectionChange("streaming");
      params.onErrorCodeChange(null);
      if (isBufferedFrame(frame)) {
        params.onBufferedFrame(frame);
      } else {
        params.onFlushBuffer();
        params.onImmediateFrame(frame);
        if (frame.kind === "subagent" || (frame.kind === "tool_result" && frame.display_kind === "subagent")) {
          params.onSubagentHint();
          params.onIncrementalTimeline();
        } else if (frame.kind === "truncated") {
          params.onIncrementalTimeline();
        }
      }
      return;
    }

    if (notice.kind === "status") {
      const status = notice.data as AgentSessionStreamStatus;
      if (!status || status.schema_revision !== "agent-session-stream-r1" || status.session_id !== params.sessionId) return;
      retryAttempt = 0;
      params.onFlushBuffer();
      params.onStatus(status);
      params.onConnectionChange("streaming");
      params.onErrorCodeChange(null);
      return;
    }

    if (notice.kind === "done") {
      const status = notice.data as AgentSessionStreamStatus | null;
      params.onFlushBuffer();
      params.onDone(status && status.session_id === params.sessionId ? status : null);
      currentSubId = "";
      clearRetryTimer();
      params.onConnectionChange("done");
      params.onErrorCodeChange(null);
      params.onRefreshSummary();
      params.onIncrementalTimeline();
      return;
    }

    if (notice.kind === "end") {
      params.onFlushBuffer();
      currentSubId = "";
      retryAttempt = 0;
      startSubscription();
      return;
    }

    params.onFlushBuffer();
    currentSubId = "";
    clearRetryTimer();
    const code = noticeErrorCode(notice);

    if (notice.kind === "access_revoked") {
      params.onConnectionChange("revoked");
      params.onErrorCodeChange(code);
    } else if (notice.kind === "reset") {
      params.onErrorCodeChange(null);
      params.onReloadTimeline();
    } else if (notice.kind === "unavailable" || notice.kind === "offline") {
      scheduleReconnect(code);
    } else {
      params.onConnectionChange("error");
      params.onErrorCodeChange(code);
    }
  };

  void listen<AgentSessionStreamNotice>("hub-agent-stream", event => handleNotice(event.payload))
    .then(stop => {
      if (cancelled) {
        stop();
        return;
      }
      unlisten = stop;
      startSubscription();
    })
    .catch(reason => {
      if (!cancelled) {
        params.onConnectionChange("error");
        params.onErrorCodeChange(codeOf(reason));
      }
    });

  return {
    reconnectNow: () => {
      if (cancelled) return;
      retryAttempt = 0;
      params.onErrorCodeChange(null);
      params.onConnectionChange("connecting");
      startSubscription();
    },
    dispose: () => {
      cancelled = true;
      const toCancel = currentSubId;
      currentSubId = "";
      clearRetryTimer();
      unlisten?.();
      if (toCancel) {
        void invoke("hub_unsubscribe_agent_session", { subscriptionId: toCancel }).catch(() => {});
      }
    },
  };
}
