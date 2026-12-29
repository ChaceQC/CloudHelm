import type {
  AgentSessionInputMode,
  AgentSessionInputView,
  AgentSessionMetrics,
  AgentSessionState,
  ApiProtocol,
  ReasoningEffort,
  ToolDisplayKind,
} from "../../types";
import type { ParsedRetrySummary } from "./sessionFormatters";

export type ToolCallStatus = "streaming" | "executing" | "returned" | "retry" | "deferred";

export interface SubagentConflictItem {
  path: string;
  excerpt?: string;
}

export interface UserMessageFeedItem {
  kind: "user_message";
  key: string;
  source: "timeline" | "stream";
  turnSeq?: number;
  seq?: number;
  runId: string | null;
  inputId: string | null;
  text: string;
  senderKind: "human" | "agent" | "system";
  mode?: AgentSessionInputMode | null;
  title?: string | null;
  createdAt: string;
  truncated?: boolean;
}

export interface SteerMessageFeedItem {
  kind: "steer_message";
  key: string;
  source: "timeline" | "stream";
  turnSeq?: number;
  seq?: number;
  runId: string | null;
  inputId: string | null;
  text: string;
  senderKind: "human" | "agent" | "system";
  interruptStreaming: boolean;
  createdAt: string;
  truncated?: boolean;
}

export interface ThinkingFeedItem {
  kind: "thinking";
  key: string;
  source: "timeline" | "stream";
  turnSeq?: number;
  seq?: number;
  runId: string | null;
  requestSequence?: number | null;
  partIndex?: number | null;
  text: string;
  streaming: boolean;
  createdAt: string;
  truncated?: boolean;
}

export interface AssistantTextFeedItem {
  kind: "assistant_text";
  key: string;
  source: "timeline" | "stream";
  turnSeq?: number;
  seq?: number;
  runId: string | null;
  requestSequence?: number | null;
  partIndex?: number | null;
  text: string;
  streaming: boolean;
  createdAt: string;
  truncated?: boolean;
}

export interface ToolCallFeedItem {
  kind: "tool_call";
  key: string;
  source: "timeline" | "stream";
  turnSeq?: number;
  seq?: number;
  runId: string | null;
  toolCallId: string;
  toolName: string;
  action: string | null;
  displayKind: ToolDisplayKind;
  toolStatus: ToolCallStatus;
  operationId: string | null;
  summary: string | null;
  argumentsSummary: string | null;
  outputSummary: string | null;
  hasFullIo: boolean;
  durationMs: number | null;
  ok: boolean | null;
  createdAt: string;
  truncated?: boolean;
}

export interface SubagentEventFeedItem {
  kind: "subagent_event";
  key: string;
  source: "timeline" | "stream";
  turnSeq?: number;
  seq?: number;
  runId: string | null;
  toolCallId: string | null;
  childSessionId: string;
  event: string;
  title: string | null;
  accessMode: "write_isolated" | "read_only" | null;
  state: AgentSessionState | null;
  branch: string | null;
  summary: string | null;
  changedFiles: string[];
  integratedCommit: string | null;
  conflicts: SubagentConflictItem[];
  reason: string | null;
  createdAt: string;
  truncated?: boolean;
}

export interface SystemNoticeFeedItem {
  kind: "system_notice";
  key: string;
  source: "timeline" | "stream";
  turnSeq?: number;
  seq?: number;
  runId: string | null;
  text: string;
  code: string | null;
  detail: string | null;
  createdAt: string;
  truncated?: boolean;
}

export interface StatusCardFeedItem {
  kind: "status_card";
  key: string;
  source: "timeline" | "stream";
  turnSeq?: number;
  seq?: number;
  runId: string | null;
  title: string;
  summary: string;
  state: string | null;
  code: string | null;
  nextAction: string | null;
  createdAt: string;
  truncated?: boolean;
}

export type ConversationFeedItem =
  | UserMessageFeedItem
  | SteerMessageFeedItem
  | ThinkingFeedItem
  | AssistantTextFeedItem
  | ToolCallFeedItem
  | SubagentEventFeedItem
  | SystemNoticeFeedItem
  | StatusCardFeedItem;

export interface ActiveRequestMeta {
  requestSequence: number | null;
  requestRecordId: string | null;
  modelName: string | null;
  apiProtocol: ApiProtocol | null;
  reasoningEffort: ReasoningEffort | null;
  serviceTier: string | null;
}

export interface SessionRetryNotice extends ParsedRetrySummary {
  createdAt: string;
}

export interface SessionThreadState {
  sessionId: string;
  sessionState: AgentSessionState;
  activeRunId: string | null;
  requestCount: number;
  cursor: number;
  lastAppliedSeq: number;
  earliestTurnSeq: number | null;
  lastTurnSeq: number;
  hasOlder: boolean;
  prependSeq: number;
  items: ConversationFeedItem[];
  pendingInputs: AgentSessionInputView[];
  metrics: AgentSessionMetrics;
  isStreamingMetrics: boolean;
  currentRequest: ActiveRequestMeta | null;
  retryNotice: SessionRetryNotice | null;
  statusHint: string | null;
  streamTruncated: boolean;
  terminalRunIds: string[];
  timelineRunIds: string[];
}
