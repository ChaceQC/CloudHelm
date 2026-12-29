import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ClipboardEvent,
  type DragEvent,
  type KeyboardEvent,
} from "react";
import {
  codeOf,
  HubError,
  listenFileTransferProgress,
  pickAndUploadFiles,
  taskPath,
  uploadInlineFiles,
  type FileTransferProgress,
  type InlineUploadFileInput,
} from "../../api";
import { formatBytes } from "../../lib/format";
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

export interface ComposerAttachedUpload {
  path: string;
  sizeBytes?: number;
  previewUrl?: string;
  contentType?: string;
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
  workspaceId?: string | null;
  workspaceMaterialized?: boolean;
  workspaceRevision?: number | null;
  onWorkspaceFilesChanged?: () => void;
  onAfterWrite?: () => void;
  onNewTask?: () => void;
}

interface WorkspaceUploadResponseBody {
  uploaded_paths?: unknown;
  skipped_paths?: unknown;
  total_bytes?: unknown;
  workspace_revision?: unknown;
}

const DRAFT_STORAGE_PREFIX = "cloudhelm:composer-draft:";
const MAX_CONTENT_CHARS = 16384;
const MAX_INLINE_UPLOAD_FILES = 64;
const MAX_INLINE_SINGLE_FILE_BYTES = 32 * 1024 * 1024;
const MAX_INLINE_TOTAL_BYTES = 64 * 1024 * 1024;
const DEFAULT_UPLOAD_LEAD_TEXT = "我已上传以下文件到工作区，请查收并处理：";
const BASE64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

const MIME_EXTENSION_MAP: Record<string, string> = {
  "image/png": ".png",
  "image/jpeg": ".jpg",
  "image/jpg": ".jpg",
  "image/webp": ".webp",
  "image/gif": ".gif",
  "image/bmp": ".bmp",
  "image/svg+xml": ".svg",
  "image/avif": ".avif",
  "text/plain": ".txt",
  "text/markdown": ".md",
  "text/csv": ".csv",
  "application/json": ".json",
  "application/pdf": ".pdf",
  "application/zip": ".zip",
};

const UPLOAD_ERROR_MESSAGES: Record<string, string> = {
  workspace_agent_running: "Agent 正在运行，请等待本轮结束或暂停后再上传",
  workspace_locked_by_handoff: "工作区当前正由其他流程或用户锁定，暂不能上传",
  workspace_not_materialized: "工作区尚未准备好，请稍候再试",
  workspace_revision_conflict: "工作区状态刚刚更新，请刷新后重试上传",
  file_upload_too_large: "上传文件总大小超过上限（单文件 32 MiB）",
  upload_file_too_large: "单个文件超过 32 MiB 上限，请精简后再上传",
  upload_total_too_large: "上传文件总大小超过上限，请分批上传",
  upload_inline_total_too_large: "单次粘贴或拖入总大小不能超过 64 MiB，大文件请点击回形针选择上传",
  upload_too_many_files: "单次上传文件数量超过上限（最多 64 个），请分批上传",
  upload_file_count_exceeded: "单次上传文件数量超过上限，请分批上传",
  upload_no_files_selected: "所选内容中没有可上传的文件",
  upload_path_invalid: "文件名包含不支持的字符，请重命名后再上传",
  upload_base64_invalid: "文件编码异常，请重新粘贴或选择文件",
  file_upload_empty: "没有收到可上传的文件内容",
  archive_invalid: "压缩包格式无效或包含不安全路径",
  archive_too_large: "压缩包解压后超过体积或文件数量上限",
};

/** 安全分块将二进制字节编码为 RFC 4648 Base64（避免对大数组使用展开调用导致栈溢出）。 */
export function bytesToBase64(bytes: Uint8Array): string {
  if (bytes.length === 0) return "";
  const parts: string[] = [];
  const chunkBytes = 3 * 4096;
  for (let offset = 0; offset < bytes.length; offset += chunkBytes) {
    const end = Math.min(offset + chunkBytes, bytes.length);
    let chunk = "";
    for (let i = offset; i < end; i += 3) {
      const b0 = bytes[i];
      const has1 = i + 1 < end;
      const has2 = i + 2 < end;
      const b1 = has1 ? bytes[i + 1] : 0;
      const b2 = has2 ? bytes[i + 2] : 0;
      const triple = (b0 << 16) | (b1 << 8) | b2;
      chunk +=
        BASE64_ALPHABET[(triple >> 18) & 0x3f]
        + BASE64_ALPHABET[(triple >> 12) & 0x3f]
        + (has1 ? BASE64_ALPHABET[(triple >> 6) & 0x3f] : "=")
        + (has2 ? BASE64_ALPHABET[triple & 0x3f] : "=");
    }
    parts.push(chunk);
  }
  return parts.join("");
}

function readFileAsBytes(file: File): Promise<Uint8Array> {
  if (typeof file.arrayBuffer === "function") {
    return file.arrayBuffer().then(buf => new Uint8Array(buf));
  }
  return new Promise<Uint8Array>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (reader.result instanceof ArrayBuffer) {
        resolve(new Uint8Array(reader.result));
      } else {
        reject(new Error("upload_file_unreadable"));
      }
    };
    reader.onerror = () => reject(new Error("upload_file_unreadable"));
    reader.readAsArrayBuffer(file);
  });
}

function formatPastedTimestamp(date: Date): string {
  const pad2 = (n: number) => String(n).padStart(2, "0");
  return (
    `${date.getFullYear()}${pad2(date.getMonth() + 1)}${pad2(date.getDate())}`
    + `-${pad2(date.getHours())}${pad2(date.getMinutes())}${pad2(date.getSeconds())}`
  );
}

function extensionFromMime(mime: string | undefined): string {
  if (!mime) return "";
  const normalized = mime.split(";")[0]?.trim().toLowerCase() ?? "";
  return MIME_EXTENSION_MAP[normalized] ?? "";
}

function extractSafeExtension(name: string): string {
  const dot = name.lastIndexOf(".");
  if (dot <= 0 || dot === name.length - 1) return "";
  const ext = name.slice(dot).toLowerCase();
  return /^\.[a-z0-9]{1,10}$/.test(ext) ? ext : "";
}

function ensureUniqueFilename(candidate: string, usedNames: Set<string>): string {
  const lowerKey = candidate.toLowerCase();
  if (!usedNames.has(lowerKey)) {
    usedNames.add(lowerKey);
    return candidate;
  }
  const dot = candidate.lastIndexOf(".");
  const stem = dot > 0 ? candidate.slice(0, dot) : candidate;
  const ext = dot > 0 ? candidate.slice(dot) : "";
  for (let suffix = 2; suffix < 1000; suffix += 1) {
    const next = `${stem}-${suffix}${ext}`;
    const nextKey = next.toLowerCase();
    if (!usedNames.has(nextKey)) {
      usedNames.add(nextKey);
      return next;
    }
  }
  const fallback = `${stem}-${Date.now()}${ext}`;
  usedNames.add(fallback.toLowerCase());
  return fallback;
}

/** 规范化粘贴/拖拽文件名：截图或无名文件按时间戳和序号命名，普通文件保留原名并过滤不安全字符。 */
export function normalizeInlineUploadFilename(
  file: Pick<File, "name" | "type">,
  index: number,
  source: "paste" | "drop",
  now: Date = new Date(),
  usedNames: Set<string> = new Set(),
): string {
  const rawBase = (file.name || "").split(/[\\/]/).pop()?.trim() ?? "";
  const genericClipboardName = rawBase === ""
    || (source === "paste" && /^(image|clipboard|screenshot|blob)(\.[a-z0-9]{1,8})?$/i.test(rawBase));

  const mimeExt = extensionFromMime(file.type);
  const rawExt = extractSafeExtension(rawBase);

  if (genericClipboardName) {
    const ext = rawExt || mimeExt || (file.type?.toLowerCase().startsWith("image/") ? ".png" : "");
    return ensureUniqueFilename(`pasted-${formatPastedTimestamp(now)}-${index}${ext}`, usedNames);
  }

  let cleaned = "";
  for (const ch of rawBase) {
    const code = ch.charCodeAt(0);
    if (code < 0x20 || code === 0x7f || '<>:"/\\|?*'.includes(ch)) {
      cleaned += "_";
    } else {
      cleaned += ch;
    }
  }
  cleaned = cleaned.replace(/\.{2,}/g, "_").trim().replace(/\.+$/g, "");

  const invalidAfterClean = !cleaned
    || cleaned === "."
    || cleaned === ".."
    || cleaned.toLowerCase() === ".git"
    || /^[a-zA-Z]:/.test(cleaned);
  if (invalidAfterClean) {
    const ext = rawExt || mimeExt;
    return ensureUniqueFilename(`pasted-${formatPastedTimestamp(now)}-${index}${ext}`, usedNames);
  }

  if (cleaned.length > 180) {
    const ext = extractSafeExtension(cleaned);
    const stemMax = Math.max(1, 180 - ext.length);
    cleaned = `${cleaned.slice(0, stemMax)}${ext}`;
  }
  return ensureUniqueFilename(cleaned, usedNames);
}

function extractTransferFiles(data: DataTransfer | null | undefined): File[] {
  if (!data) return [];
  const result: File[] = [];
  const fileSigCounts = new Map<string, number>();
  const sigOf = (f: File) => `${f.name}\0${f.size}\0${f.type}\0${f.lastModified}`;

  if (data.files && data.files.length > 0) {
    for (let i = 0; i < data.files.length; i += 1) {
      const f = data.files[i];
      if (!f) continue;
      result.push(f);
      const sig = sigOf(f);
      fileSigCounts.set(sig, (fileSigCounts.get(sig) ?? 0) + 1);
    }
  }

  if (data.items && data.items.length > 0) {
    for (let i = 0; i < data.items.length; i += 1) {
      const item = data.items[i];
      if (!item || item.kind !== "file") continue;
      const f = typeof item.getAsFile === "function" ? item.getAsFile() : null;
      if (!f) continue;
      const sig = sigOf(f);
      const count = fileSigCounts.get(sig) ?? 0;
      if (count > 0) {
        fileSigCounts.set(sig, count - 1);
        continue;
      }
      result.push(f);
    }
  }

  return result;
}

function hasFilesInTransfer(data: DataTransfer | null | undefined): boolean {
  if (!data) return false;
  if (data.files && data.files.length > 0) return true;
  if (data.types) {
    for (let i = 0; i < data.types.length; i += 1) {
      if (data.types[i] === "Files") return true;
    }
  }
  return false;
}

function displayUploadLabel(workspacePath: string): string {
  return workspacePath.startsWith("uploads/")
    ? workspacePath.slice("uploads/".length)
    : workspacePath;
}

function baseNameOfPath(path: string): string {
  return path.split("/").pop() ?? path;
}

function encodeWorkspaceLinkPath(filePath: string): string {
  return filePath
    .split("/")
    .map(segment => encodeURIComponent(segment))
    .join("/");
}

/** 将用户输入的正文与已上传文件路径列表拼装为带可点击下载链接的消息内容。 */
export function composeMessageWithUploads(
  draftText: string,
  uploadedPaths: readonly string[],
  maxChars = MAX_CONTENT_CHARS,
): string {
  const trimmed = draftText.trim();
  const uniquePaths = Array.from(
    new Set(uploadedPaths.map(item => item.trim()).filter(Boolean)),
  );
  if (uniquePaths.length === 0) return trimmed;

  const lead = trimmed || DEFAULT_UPLOAD_LEAD_TEXT;
  const header = `${lead}\n\n已上传到工作区的文件：`;
  const lines: string[] = [];
  let currentLength = header.length;

  for (let i = 0; i < uniquePaths.length; i += 1) {
    const filePath = uniquePaths[i];
    const line = `- [${filePath}](cloudhelm-file://workspace/${encodeWorkspaceLinkPath(filePath)})`;
    const remaining = uniquePaths.length - i;
    const overflowHint = remaining > 0
      ? `\n- …其余 ${remaining} 个文件已上传到工作区 uploads/ 目录`
      : "";
    if (currentLength + 1 + line.length + overflowHint.length > maxChars && lines.length > 0) {
      lines.push(`- …其余 ${remaining} 个文件已上传到工作区 uploads/ 目录`);
      break;
    }
    lines.push(line);
    currentLength += 1 + line.length;
  }

  return `${header}\n${lines.join("\n")}`;
}

function formatUploadError(error: unknown): { code: string; prefix: string } {
  const rawCode = codeOf(error);
  if (error instanceof HubError && error.serverMessage) {
    return {
      prefix: "上传失败",
      code: `${error.serverMessage}（${rawCode}）`,
    };
  }
  const friendly = UPLOAD_ERROR_MESSAGES[rawCode];
  if (friendly) {
    return {
      prefix: "上传失败",
      code: `${friendly}（${rawCode}）`,
    };
  }
  return { prefix: "上传失败", code: rawCode };
}

function formatUploadPhaseLabel(phase: FileTransferProgress["phase"]): string {
  switch (phase) {
    case "scanning":
      return "正在扫描文件…";
    case "preparing":
      return "正在打包文件…";
    case "uploading":
      return "正在上传到工作区…";
    default:
      return "正在处理上传…";
  }
}

function PaperclipSvg() {
  return (
    <svg width="15" height="15" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M11.6 4.7L6.3 10a1.75 1.75 0 1 1-2.48-2.48l5.8-5.8a3.1 3.1 0 1 1 4.38 4.38l-6.15 6.15a4.45 4.45 0 0 1-6.3-6.3l5.15-5.15"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function SmallFileSvg() {
  return (
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M3.5 2h6.2L13 5.3V13a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1Z"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinejoin="round"
      />
      <path d="M9.5 2v3.5H13" stroke="currentColor" strokeWidth="1.25" strokeLinejoin="round" />
    </svg>
  );
}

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
  workspaceId = null,
  workspaceMaterialized = false,
  workspaceRevision = null,
  onWorkspaceFilesChanged,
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
  const [errorPrefix, setErrorPrefix] = useState("操作未完成");
  const [attachedUploads, setAttachedUploads] = useState<ComposerAttachedUpload[]>([]);
  const [uploading, setUploading] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<FileTransferProgress | null>(null);
  const [isDragOver, setIsDragOver] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const activeTransferIdRef = useRef<string | null>(null);
  const uploadSeqRef = useRef(1);
  const dragDepthRef = useRef(0);
  const ownedPreviewUrlsRef = useRef<Set<string>>(new Set());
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

  const revokePreviewUrl = useCallback((url: string | undefined) => {
    if (!url || !ownedPreviewUrlsRef.current.has(url)) return;
    ownedPreviewUrlsRef.current.delete(url);
    if (typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
      URL.revokeObjectURL(url);
    }
  }, []);

  const revokeAllPreviewUrls = useCallback(() => {
    for (const url of ownedPreviewUrlsRef.current) {
      if (typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
        URL.revokeObjectURL(url);
      }
    }
    ownedPreviewUrlsRef.current.clear();
  }, []);

  useEffect(() => () => revokeAllPreviewUrls(), [revokeAllPreviewUrls]);

  useEffect(() => {
    setDraft(loadDraft(sessionId));
    setEditingInputId(null);
    setEditingText("");
    setErrorCode("");
    setErrorPrefix("操作未完成");
    setStopping(false);
    revokeAllPreviewUrls();
    setAttachedUploads([]);
    setUploadProgress(null);
    setIsDragOver(false);
    dragDepthRef.current = 0;
    activeTransferIdRef.current = null;
  }, [sessionId, revokeAllPreviewUrls]);

  useEffect(() => {
    if (!isActive) setStopping(false);
  }, [isActive]);

  useEffect(() => {
    if (isReadOnlyMode) return;
    let disposed = false;
    let unlisten: (() => void) | undefined;
    void listenFileTransferProgress(event => {
      if (disposed || event.direction !== "upload") return;
      const activeId = activeTransferIdRef.current;
      if (!activeId || event.transfer_id !== activeId) return;
      if (event.phase === "completed" || event.phase === "failed") {
        setUploadProgress(null);
        return;
      }
      setUploadProgress(event);
    })
      .then(fn => {
        if (disposed) fn();
        else unlisten = fn;
      })
      .catch(() => {
        // 非 Tauri 环境下忽略原生传输事件订阅异常
      });
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, [isReadOnlyMode]);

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

  const normalizedWorkspaceId = workspaceId?.trim() || "";
  const uploadDisabledReason = isReadOnlyMode
    ? (readOnlyReason || "当前会话不可上传文件")
    : isActive
      ? "Agent 正在运行，等待本轮结束或暂停后可上传文件"
      : !normalizedWorkspaceId || !workspaceMaterialized
        ? "工作区准备好后可在这里直接上传文件"
        : commandDisabledReason
          ? commandDisabledReason
          : uploading
            ? "正在上传文件…"
            : undefined;

  const updateDraft = (value: string) => {
    setDraft(value);
    saveDraft(sessionId, value);
    if (errorCode) {
      setErrorCode("");
      setErrorPrefix("操作未完成");
    }
  };

  const switchMode = useCallback((next: AgentSessionInputMode) => {
    setSendMode(next);
    if (next !== "steer") setInterruptStreaming(false);
  }, []);

  const handlePickFiles = useCallback(async () => {
    if (!normalizedWorkspaceId || uploadDisabledReason) return;
    const transferId = `composer-upload-${Date.now()}-${uploadSeqRef.current++}`;
    activeTransferIdRef.current = transferId;
    setUploading(true);
    setUploadProgress(null);
    setErrorCode("");
    setErrorPrefix("操作未完成");
    try {
      const reply = await pickAndUploadFiles<WorkspaceUploadResponseBody>({
        generation: hub.generation ?? undefined,
        route: `/api/workspaces/${encodeURIComponent(normalizedWorkspaceId)}/files/upload`,
        pickMode: "files",
        targetDir: "uploads",
        extractArchive: false,
        expectedWorkspaceRevision: workspaceRevision ?? undefined,
        transferId,
      });
      if (reply.cancelled) return;
      const body = reply.body;
      const uploadedPaths = Array.isArray(body?.uploaded_paths)
        ? body.uploaded_paths.filter((item): item is string => typeof item === "string" && item.trim().length > 0)
        : [];
      const totalBytes = typeof body?.total_bytes === "number"
        ? body.total_bytes
        : typeof reply.total_bytes === "number"
          ? reply.total_bytes
          : undefined;
      if (uploadedPaths.length > 0) {
        setAttachedUploads(prev => {
          const map = new Map(prev.map(item => [item.path, item]));
          for (const uploadedPath of uploadedPaths) {
            const existing = map.get(uploadedPath);
            if (existing?.previewUrl) revokePreviewUrl(existing.previewUrl);
            map.set(uploadedPath, {
              path: uploadedPath,
              sizeBytes: uploadedPaths.length === 1 ? totalBytes : undefined,
            });
          }
          return Array.from(map.values());
        });
      }
      onWorkspaceFilesChanged?.();
    } catch (error) {
      const formatted = formatUploadError(error);
      setErrorPrefix(formatted.prefix);
      setErrorCode(formatted.code);
    } finally {
      if (activeTransferIdRef.current === transferId) {
        activeTransferIdRef.current = null;
      }
      setUploading(false);
      setUploadProgress(null);
    }
  }, [
    normalizedWorkspaceId,
    uploadDisabledReason,
    hub.generation,
    workspaceRevision,
    onWorkspaceFilesChanged,
    revokePreviewUrl,
  ]);

  const uploadInlineBrowserFiles = useCallback(async (
    files: readonly File[],
    source: "paste" | "drop",
  ) => {
    if (files.length === 0) return;
    if (uploadDisabledReason || !normalizedWorkspaceId) {
      setErrorPrefix("暂不能上传");
      setErrorCode(uploadDisabledReason || "工作区准备好后可在这里直接上传文件");
      return;
    }
    if (files.length > MAX_INLINE_UPLOAD_FILES) {
      const formatted = formatUploadError("upload_too_many_files");
      setErrorPrefix(formatted.prefix);
      setErrorCode(formatted.code);
      return;
    }
    let totalBytesCheck = 0;
    for (const file of files) {
      if (file.size > MAX_INLINE_SINGLE_FILE_BYTES) {
        const formatted = formatUploadError("upload_file_too_large");
        setErrorPrefix(formatted.prefix);
        setErrorCode(formatted.code);
        return;
      }
      totalBytesCheck += file.size;
      if (totalBytesCheck > MAX_INLINE_TOTAL_BYTES) {
        const formatted = formatUploadError("upload_inline_total_too_large");
        setErrorPrefix(formatted.prefix);
        setErrorCode(formatted.code);
        return;
      }
    }

    const transferId = `composer-inline-${Date.now()}-${uploadSeqRef.current++}`;
    activeTransferIdRef.current = transferId;
    setUploading(true);
    setUploadProgress(null);
    setErrorCode("");
    setErrorPrefix("操作未完成");

    interface PreparedInlineMeta {
      filename: string;
      sizeBytes: number;
      contentType?: string;
      previewUrl?: string;
    }

    const preparedMetas: PreparedInlineMeta[] = [];
    const adoptedPreviewUrls = new Set<string>();
    const now = new Date();
    const usedNames = new Set<string>();

    try {
      const payloadFiles: InlineUploadFileInput[] = [];
      for (let i = 0; i < files.length; i += 1) {
        const file = files[i];
        const filename = normalizeInlineUploadFilename(file, i + 1, source, now, usedNames);
        const bytes = await readFileAsBytes(file);
        const contentType = file.type?.trim() || undefined;
        let previewUrl: string | undefined;
        if (
          contentType?.toLowerCase().startsWith("image/")
          && typeof URL !== "undefined"
          && typeof URL.createObjectURL === "function"
        ) {
          previewUrl = URL.createObjectURL(file);
          ownedPreviewUrlsRef.current.add(previewUrl);
        }
        payloadFiles.push({
          filename,
          contentBase64: bytesToBase64(bytes),
          contentType,
        });
        preparedMetas.push({
          filename,
          sizeBytes: bytes.byteLength,
          contentType,
          previewUrl,
        });
      }

      const reply = await uploadInlineFiles<WorkspaceUploadResponseBody>({
        generation: hub.generation ?? undefined,
        route: `/api/workspaces/${encodeURIComponent(normalizedWorkspaceId)}/files/upload`,
        files: payloadFiles,
        targetDir: "uploads",
        expectedWorkspaceRevision: workspaceRevision ?? undefined,
        transferId,
      });

      const body = reply.body;
      const uploadedPaths = Array.isArray(body?.uploaded_paths)
        ? body.uploaded_paths.filter((item): item is string => typeof item === "string" && item.trim().length > 0)
        : [];

      if (uploadedPaths.length > 0) {
        const metaByName = new Map<string, PreparedInlineMeta>();
        for (const meta of preparedMetas) {
          metaByName.set(meta.filename.toLowerCase(), meta);
        }
        const resolvedItems: ComposerAttachedUpload[] = uploadedPaths.map((uploadedPath, idx) => {
          const matched = metaByName.get(baseNameOfPath(uploadedPath).toLowerCase())
            ?? (uploadedPaths.length === preparedMetas.length ? preparedMetas[idx] : undefined);
          if (matched?.previewUrl) {
            adoptedPreviewUrls.add(matched.previewUrl);
          }
          return {
            path: uploadedPath,
            sizeBytes: matched?.sizeBytes,
            previewUrl: matched?.previewUrl,
            contentType: matched?.contentType,
          };
        });

        setAttachedUploads(prev => {
          const map = new Map(prev.map(item => [item.path, item]));
          for (const nextItem of resolvedItems) {
            const existing = map.get(nextItem.path);
            if (existing?.previewUrl && existing.previewUrl !== nextItem.previewUrl) {
              revokePreviewUrl(existing.previewUrl);
            }
            map.set(nextItem.path, nextItem);
          }
          return Array.from(map.values());
        });
      }

      onWorkspaceFilesChanged?.();
    } catch (error) {
      const formatted = formatUploadError(error);
      setErrorPrefix(formatted.prefix);
      setErrorCode(formatted.code);
    } finally {
      for (const meta of preparedMetas) {
        if (meta.previewUrl && !adoptedPreviewUrls.has(meta.previewUrl)) {
          revokePreviewUrl(meta.previewUrl);
        }
      }
      if (activeTransferIdRef.current === transferId) {
        activeTransferIdRef.current = null;
      }
      setUploading(false);
      setUploadProgress(null);
    }
  }, [
    uploadDisabledReason,
    normalizedWorkspaceId,
    hub.generation,
    workspaceRevision,
    onWorkspaceFilesChanged,
    revokePreviewUrl,
  ]);

  const handlePaste = useCallback((e: ClipboardEvent<HTMLTextAreaElement>) => {
    const files = extractTransferFiles(e.clipboardData);
    if (files.length === 0) return;
    e.preventDefault();
    void uploadInlineBrowserFiles(files, "paste");
  }, [uploadInlineBrowserFiles]);

  const handleDragEnter = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (!hasFilesInTransfer(e.dataTransfer)) return;
    e.preventDefault();
    dragDepthRef.current += 1;
    setIsDragOver(true);
  }, []);

  const handleDragOver = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (!hasFilesInTransfer(e.dataTransfer)) return;
    e.preventDefault();
    if (e.dataTransfer) {
      e.dataTransfer.dropEffect = uploadDisabledReason ? "none" : "copy";
    }
    setIsDragOver(true);
  }, [uploadDisabledReason]);

  const handleDragLeave = useCallback((e: DragEvent<HTMLDivElement>) => {
    if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
      dragDepthRef.current = 0;
      setIsDragOver(false);
      return;
    }
    dragDepthRef.current = Math.max(0, dragDepthRef.current - 1);
    if (dragDepthRef.current === 0) setIsDragOver(false);
  }, []);

  const handleDrop = useCallback((e: DragEvent<HTMLDivElement>) => {
    const files = extractTransferFiles(e.dataTransfer);
    const hasFiles = files.length > 0 || hasFilesInTransfer(e.dataTransfer);
    if (!hasFiles) return;
    e.preventDefault();
    e.stopPropagation();
    dragDepthRef.current = 0;
    setIsDragOver(false);
    if (files.length > 0) {
      void uploadInlineBrowserFiles(files, "drop");
    }
  }, [uploadInlineBrowserFiles]);

  const clearAllAttachedUploads = useCallback(() => {
    setAttachedUploads(prev => {
      for (const item of prev) revokePreviewUrl(item.previewUrl);
      return [];
    });
  }, [revokePreviewUrl]);

  const removeAttachedUpload = useCallback((pathToRemove: string) => {
    setAttachedUploads(prev => {
      const target = prev.find(item => item.path === pathToRemove);
      if (target?.previewUrl) revokePreviewUrl(target.previewUrl);
      return prev.filter(item => item.path !== pathToRemove);
    });
  }, [revokePreviewUrl]);

  const handleSend = useCallback(async () => {
    const finalContent = composeMessageWithUploads(
      draft,
      attachedUploads.map(item => item.path),
    );
    if (!finalContent || submitting || uploading || isReadOnlyMode || commandDisabledReason) return;
    setSubmitting(true);
    setErrorCode("");
    setErrorPrefix("操作未完成");
    const effectiveMode: AgentSessionInputMode = isActive ? sendMode : "queue";
    const extraBody: Record<string, unknown> = {
      content: finalContent,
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
        clearAllAttachedUploads();
        if (effectiveMode === "steer") setInterruptStreaming(false);
        onAfterWrite?.();
      } else if (outcome.error) {
        setErrorPrefix("操作未完成");
        setErrorCode(outcome.error);
      }
    } finally {
      setSubmitting(false);
    }
  }, [
    draft, attachedUploads, submitting, uploading, isReadOnlyMode, commandDisabledReason, isActive, sendMode,
    interruptStreaming, modelOverride, executeWithVersionRetry, sessionBaseRoute,
    sendLockKey, sessionId, onAfterWrite, clearAllAttachedUploads,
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
      if (outcome.error) {
        setErrorPrefix("操作未完成");
        setErrorCode(outcome.error);
      }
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
      if (!outcome.ok && outcome.error) {
        setErrorPrefix("操作未完成");
        setErrorCode(outcome.error);
      }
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
    : "输入消息（支持直接 Ctrl+V 粘贴截图或文件，Enter 发送）";

  const uploadPercent = uploadProgress && uploadProgress.total_bytes > 0
    ? Math.min(100, Math.round((uploadProgress.sent_bytes / uploadProgress.total_bytes) * 100))
    : null;
  const canSendMessage = (Boolean(draft.trim()) || attachedUploads.length > 0)
    && !submitting
    && !uploading
    && !commandDisabledReason;

  return (
    <div className="ch-composer-wrap">
      <div className="ch-composer-inner">
        {errorCode && (
          <ErrorNotice
            code={errorCode}
            prefix={errorPrefix}
            action={(
              <button
                type="button"
                className="ch-btn ch-btn-xs ch-btn-ghost"
                aria-label="关闭错误提示"
                title="关闭错误提示"
                onClick={() => {
                  setErrorCode("");
                  setErrorPrefix("操作未完成");
                }}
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

        {!isReadOnlyMode && (uploading || uploadProgress) && (
          <div className="ch-composer-upload-progress" role="status" aria-live="polite">
            <div className="ch-composer-upload-progress-head">
              <span className="ch-composer-upload-progress-label">
                {uploadProgress ? formatUploadPhaseLabel(uploadProgress.phase) : "正在上传文件到工作区…"}
                {uploadProgress?.current_file ? ` · ${uploadProgress.current_file}` : ""}
              </span>
              <span className="ch-composer-upload-progress-meta">
                {uploadProgress && uploadProgress.total_bytes > 0
                  ? `${formatBytes(uploadProgress.sent_bytes)} / ${formatBytes(uploadProgress.total_bytes)}${uploadPercent !== null ? ` (${uploadPercent}%)` : ""}`
                  : uploadProgress?.files_count
                    ? `共 ${uploadProgress.files_count} 个文件`
                    : ""}
              </span>
            </div>
            <div
              className="ch-composer-upload-progress-track"
              role="progressbar"
              aria-label="文件上传进度"
              aria-valuemin={0}
              aria-valuemax={100}
              aria-valuenow={uploadPercent ?? undefined}
            >
              <div
                className={`ch-composer-upload-progress-fill${uploadPercent === null ? " is-indeterminate" : ""}`}
                style={uploadPercent !== null ? { width: `${uploadPercent}%` } : undefined}
              />
            </div>
          </div>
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
          <div
            className={`ch-composer-card${isDragOver ? " is-drag-over" : ""}`}
            onDragEnter={handleDragEnter}
            onDragOver={handleDragOver}
            onDragLeave={handleDragLeave}
            onDrop={handleDrop}
          >
            {isDragOver && (
              <div
                className={`ch-composer-drop-overlay${uploadDisabledReason ? " is-disabled" : ""}`}
                role="status"
                aria-live="polite"
              >
                <PaperclipSvg />
                <span>{uploadDisabledReason ?? "松开即可上传到工作区"}</span>
              </div>
            )}

            {attachedUploads.length > 0 && (
              <div className="ch-composer-upload-strip" role="region" aria-label="已上传的附件文件">
                <div className="ch-composer-upload-strip-head">
                  <span>已上传 {attachedUploads.length} 个文件（将随本次消息发给 Agent）</span>
                  {attachedUploads.length > 1 && (
                    <button
                      type="button"
                      className="ch-composer-upload-clear-btn"
                      onClick={clearAllAttachedUploads}
                    >
                      清空引用
                    </button>
                  )}
                </div>
                <div className="ch-composer-upload-chips">
                  {attachedUploads.map(item => {
                    const displayName = displayUploadLabel(item.path);
                    const isImage = Boolean(item.previewUrl);
                    return (
                      <span
                        key={item.path}
                        className={`ch-composer-upload-chip${isImage ? " is-image" : ""}`}
                        title={item.path}
                      >
                        {isImage ? (
                          <img
                            className="ch-composer-upload-thumb"
                            src={item.previewUrl}
                            alt={displayName}
                          />
                        ) : (
                          <span className="ch-composer-upload-chip-icon">
                            <SmallFileSvg />
                          </span>
                        )}
                        <span className="ch-composer-upload-chip-meta">
                          <span className="ch-composer-upload-chip-path">{displayName}</span>
                          {typeof item.sizeBytes === "number" && (
                            <span className="ch-composer-upload-chip-size">{formatBytes(item.sizeBytes)}</span>
                          )}
                        </span>
                        <button
                          type="button"
                          className="ch-composer-upload-chip-remove"
                          aria-label={`移除附件引用 ${item.path}`}
                          title="仅从本次消息附带清单中移除，不删除工作区文件"
                          onClick={() => removeAttachedUpload(item.path)}
                        >
                          <IconClose size={12} />
                        </button>
                      </span>
                    );
                  })}
                </div>
              </div>
            )}

            <textarea
              ref={textareaRef}
              className="ch-composer-textarea"
              value={draft}
              maxLength={MAX_CONTENT_CHARS}
              placeholder={placeholder}
              aria-label={inputAriaLabel}
              onChange={e => updateDraft(e.target.value)}
              onPaste={handlePaste}
              onKeyDown={handleKeyDown}
            />

            <div className="ch-composer-bar">
              <div className="ch-composer-bar-tools">
                <button
                  type="button"
                  className={`ch-composer-attach-btn${uploading ? " is-uploading" : ""}`}
                  disabled={Boolean(uploadDisabledReason)}
                  aria-label="上传文件"
                  title={uploadDisabledReason ?? "选择文件上传（也支持直接 Ctrl+V 粘贴截图/文件）"}
                  onClick={() => void handlePickFiles()}
                >
                  <PaperclipSvg />
                </button>

                <ComposerModelPopover
                  modelCatalog={modelCatalog}
                  sessionPolicy={sessionPolicy}
                  currentRequest={currentRequest}
                  override={modelOverride}
                  onChangeOverride={setModelOverride}
                  metrics={metrics}
                  disabled={submitting}
                />
              </div>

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
                  disabled={!canSendMessage}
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
