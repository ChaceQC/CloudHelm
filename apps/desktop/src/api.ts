import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";
import { dedupedRead, type DedupedReadOptions } from "./lib/queryCache";
import type {
  ChangePasswordResult,
  Connected,
  HttpReply,
  HubRequest,
  Json,
  Reply,
  SavedAccount,
  SyncDomain,
} from "./types";

export interface HubErrorDetails {
  serverMessage?: string;
  hint?: string;
}

export class HubError extends Error {
  public serverMessage?: string;
  public hint?: string;

  constructor(
    public code: string,
    public status = 0,
    public blockingObjects: string[] = [],
    details?: HubErrorDetails,
  ) {
    super(code);
    this.name = "HubError";
    if (details?.serverMessage) this.serverMessage = details.serverMessage;
    if (details?.hint) this.hint = details.hint;
  }
}

function readOptionalText(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  return trimmed || undefined;
}

function readBlockingObjects(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === "string" && item.trim().length > 0);
}

function buildErrorFromBody(
  body: Json | undefined,
  fallbackCode: string,
  status: number,
): HubError {
  const code = readOptionalText(body?.code) ?? fallbackCode;
  const serverMessage = readOptionalText(body?.message);
  const hint = readOptionalText(body?.hint);
  const blockingObjects = readBlockingObjects(body?.blocking_object_ids);
  return new HubError(code, status, blockingObjects, { serverMessage, hint });
}

export function parseBridgeError(error: unknown, fallbackCode = "hub_unavailable"): HubError {
  if (error instanceof HubError) return error;
  if (typeof error === "string") {
    const trimmed = error.trim();
    if (trimmed.startsWith("{") && trimmed.endsWith("}")) {
      try {
        const parsed = JSON.parse(trimmed) as Json;
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          const status = typeof parsed.status === "number" ? parsed.status : 0;
          return buildErrorFromBody(parsed, fallbackCode, status);
        }
      } catch {
        // 非 JSON 错误字符串按原始错误码处理
      }
    }
    return new HubError(trimmed || fallbackCode);
  }
  return new HubError(fallbackCode);
}

export function request(generation: string, input: HubRequest & { method: "GET" }): Promise<HttpReply>;
export function request(generation: string, input: HubRequest): Promise<Reply>;
export async function request(generation: string, input: HubRequest): Promise<Reply> {
  try {
    return await invoke<Reply>("hub_request", { generation, request: input });
  } catch (error) {
    throw parseBridgeError(error);
  }
}

export function read<T>(
  generation: string,
  route: string,
  options?: DedupedReadOptions,
): Promise<T> {
  return dedupedRead<T>(
    generation,
    route,
    async () => {
      const reply = await request(generation, { method: "GET", route });
      if (reply.status !== 200) {
        throw buildErrorFromBody(reply.body, "query_failed", reply.status);
      }
      return reply.body as T;
    },
    options,
  );
}

export async function postRead<T>(generation: string, route: string, body: Json): Promise<T> {
  const reply = await request(generation, { method: "POST", route, body });
  if ("rejection" in reply) {
    const { rejection } = reply;
    throw new HubError(
      rejection.code,
      rejection.status,
      readBlockingObjects(rejection.result?.blocking_object_ids),
      {
        serverMessage: rejection.message ?? readOptionalText(rejection.result?.message),
        hint: rejection.hint ?? readOptionalText(rejection.result?.hint),
      },
    );
  }
  if (reply.receipt) {
    if (reply.receipt.status < 200 || reply.receipt.status >= 300) {
      throw buildErrorFromBody(reply.receipt.result, "query_failed", reply.receipt.status);
    }
    return reply.receipt.result as T;
  }
  if (reply.status < 200 || reply.status >= 300) {
    throw buildErrorFromBody(reply.body, "query_failed", reply.status);
  }
  return reply.body as T;
}

export interface SecretSubmitResponse<T> {
  body: T;
  affected_domains: SyncDomain[];
  affected_binding_ids: string[];
}

interface RawSecretReply {
  status: number;
  body: Json;
  affected_domains?: SyncDomain[];
  affected_binding_ids?: string[];
}

export async function submitSecretWithMeta<T>(
  generation: string,
  route: string,
  body: Json,
): Promise<SecretSubmitResponse<T>> {
  let reply: RawSecretReply;
  try {
    reply = await invoke<RawSecretReply>("hub_submit_secret", { generation, route, body });
  } catch (error) {
    throw parseBridgeError(error);
  }
  if (reply.status < 200 || reply.status >= 300) {
    throw buildErrorFromBody(reply.body, "secret_submit_failed", reply.status);
  }
  return {
    body: reply.body as T,
    affected_domains: Array.isArray(reply.affected_domains) ? reply.affected_domains : [],
    affected_binding_ids: Array.isArray(reply.affected_binding_ids) ? reply.affected_binding_ids : [],
  };
}

export async function submitSecret<T>(generation: string, route: string, body: Json): Promise<T> {
  const res = await submitSecretWithMeta<T>(generation, route, body);
  return res.body;
}

export async function loginWithPassword(
  generation: string,
  baseUrl: string,
  username: string,
  password: string,
  devLoopback: boolean,
  rememberAccount = true,
  autoLogin = false,
): Promise<Connected> {
  try {
    return await invoke<Connected>("hub_login_password", {
      generation,
      baseUrl,
      username,
      password,
      devLoopback,
      rememberAccount,
      autoLogin,
    });
  } catch (error) {
    throw parseBridgeError(error, "authentication_failed");
  }
}

export async function loginWithPairing(
  generation: string,
  baseUrl: string,
  pairingCode: string,
  devLoopback: boolean,
  rememberAccount = true,
  autoLogin = false,
): Promise<Connected> {
  try {
    return await invoke<Connected>("hub_login_pairing", {
      generation,
      baseUrl,
      pairingCode,
      devLoopback,
      rememberAccount,
      autoLogin,
    });
  } catch (error) {
    throw parseBridgeError(error, "authentication_failed");
  }
}

export async function listSavedAccounts(): Promise<SavedAccount[]> {
  try {
    return await invoke<SavedAccount[]>("hub_saved_accounts_list");
  } catch (error) {
    throw parseBridgeError(error);
  }
}

export async function loginSavedAccount(
  generation: string,
  accountId: string,
): Promise<Connected> {
  try {
    return await invoke<Connected>("hub_login_saved_account", {
      generation,
      accountId,
    });
  } catch (error) {
    throw parseBridgeError(error, "authentication_failed");
  }
}

export async function removeSavedAccount(
  accountId: string,
  revokeRemote = true,
  purgeCache = true,
): Promise<void> {
  try {
    await invoke<void>("hub_remove_saved_account", {
      accountId,
      revokeRemote,
      purgeCache,
    });
  } catch (error) {
    throw parseBridgeError(error);
  }
}

export async function setAccountAutoLogin(
  accountId: string,
  enabled: boolean,
): Promise<SavedAccount[]> {
  try {
    return await invoke<SavedAccount[]>("hub_set_account_auto_login", {
      accountId,
      enabled,
    });
  } catch (error) {
    throw parseBridgeError(error);
  }
}

export async function changePassword(
  generation: string,
  currentPassword: string,
  newPassword: string,
): Promise<ChangePasswordResult> {
  try {
    return await invoke<ChangePasswordResult>("hub_change_password", {
      generation,
      currentPassword,
      newPassword,
    });
  } catch (error) {
    throw parseBridgeError(error, "request_failed");
  }
}

export async function logoutSession(removeAccount = false): Promise<string> {
  try {
    return await invoke<string>("hub_logout", { removeAccount });
  } catch (error) {
    throw parseBridgeError(error);
  }
}

export type FilePickMode = "files" | "directory" | "archive";

export interface FileTransferProgress {
  transfer_id: string;
  direction: "upload" | "download";
  phase: "scanning" | "preparing" | "uploading" | "downloading" | "completed" | "failed";
  sent_bytes: number;
  total_bytes: number;
  current_file?: string | null;
  files_count?: number | null;
}

export interface PickAndUploadOptions {
  generation?: string;
  route: string;
  pickMode: FilePickMode;
  targetDir?: string;
  extractArchive?: boolean;
  commitMessage?: string;
  expectedCommit?: string;
  branch?: string;
  displayName?: string;
  defaultBranch?: string;
  expectedWorkspaceRevision?: number;
  expectedProjectRevision?: number;
  transferId?: string;
  idempotencyKey?: string;
}

export interface PickAndUploadReply<T = Json> {
  cancelled: boolean;
  status?: number;
  body?: T;
  transfer_id?: string;
  files_count?: number;
  total_bytes?: number;
}

export async function pickAndUploadFiles<T = Json>(
  options: PickAndUploadOptions,
): Promise<PickAndUploadReply<T>> {
  let reply: PickAndUploadReply<Json>;
  try {
    reply = await invoke<PickAndUploadReply<Json>>("hub_pick_and_upload_files", {
      route: options.route,
      pickMode: options.pickMode,
      targetDir: options.targetDir,
      extractArchive: options.extractArchive,
      commitMessage: options.commitMessage,
      expectedCommit: options.expectedCommit,
      branch: options.branch,
      displayName: options.displayName,
      defaultBranch: options.defaultBranch,
      expectedWorkspaceRevision: options.expectedWorkspaceRevision,
      expectedProjectRevision: options.expectedProjectRevision,
      transferId: options.transferId,
      generation: options.generation,
      idempotencyKey: options.idempotencyKey,
    });
  } catch (error) {
    throw parseBridgeError(error, "file_upload_failed");
  }
  if (!reply.cancelled && typeof reply.status === "number" && (reply.status < 200 || reply.status >= 300)) {
    throw buildErrorFromBody(reply.body, "file_upload_failed", reply.status);
  }
  return reply as PickAndUploadReply<T>;
}

export interface InlineUploadFileInput {
  filename: string;
  contentBase64: string;
  contentType?: string;
}

export interface UploadInlineFilesOptions {
  generation?: string;
  route: string;
  files: readonly InlineUploadFileInput[];
  targetDir?: string;
  expectedWorkspaceRevision?: number;
  transferId?: string;
  idempotencyKey?: string;
}

export interface UploadInlineFilesReply<T = Json> {
  status: number;
  body: T;
  transfer_id: string;
  files_count: number;
  total_bytes: number;
}

export async function uploadInlineFiles<T = Json>(
  options: UploadInlineFilesOptions,
): Promise<UploadInlineFilesReply<T>> {
  let reply: UploadInlineFilesReply<Json>;
  try {
    reply = await invoke<UploadInlineFilesReply<Json>>("hub_upload_inline_files", {
      route: options.route,
      files: options.files.map(file => ({
        filename: file.filename,
        content_base64: file.contentBase64,
        ...(file.contentType ? { content_type: file.contentType } : {}),
      })),
      targetDir: options.targetDir,
      expectedWorkspaceRevision: options.expectedWorkspaceRevision,
      generation: options.generation,
      transferId: options.transferId,
      idempotencyKey: options.idempotencyKey,
    });
  } catch (error) {
    throw parseBridgeError(error, "file_upload_failed");
  }
  if (reply.status < 200 || reply.status >= 300) {
    throw buildErrorFromBody(reply.body, "file_upload_failed", reply.status);
  }
  return reply as UploadInlineFilesReply<T>;
}

export interface DownloadFileOptions {
  generation?: string;
  route: string;
  suggestedFilename: string;
  transferId?: string;
}

export interface DownloadFileReply {
  cancelled: boolean;
  saved_path?: string;
  bytes_written?: number;
  content_type?: string;
  transfer_id?: string;
}

export async function downloadFile(options: DownloadFileOptions): Promise<DownloadFileReply> {
  try {
    return await invoke<DownloadFileReply>("hub_download_file", {
      route: options.route,
      suggestedFilename: options.suggestedFilename,
      transferId: options.transferId,
      generation: options.generation,
    });
  } catch (error) {
    throw parseBridgeError(error, "file_download_failed");
  }
}

export interface BinaryPreviewReply {
  content_type: string;
  base64: string;
  size_bytes: number;
}

export async function fetchBinaryPreview(
  route: string,
  generation?: string,
): Promise<BinaryPreviewReply> {
  try {
    return await invoke<BinaryPreviewReply>("hub_fetch_binary_preview", {
      route,
      generation,
    });
  } catch (error) {
    throw parseBridgeError(error, "file_preview_failed");
  }
}

export function listenFileTransferProgress(
  handler: (event: FileTransferProgress) => void,
): Promise<UnlistenFn> {
  return listen<FileTransferProgress>("cloudhelm://file-transfer-progress", e => {
    if (e.payload) handler(e.payload);
  });
}

export const objectPath = (project: string, kind: string, id: string) =>
  `/api/projects/${encodeURIComponent(project)}/${kind}/${encodeURIComponent(id)}`;
export const taskPath = (id: string) => `/api/tasks/${encodeURIComponent(id)}`;
export const stringify = (value: unknown) => JSON.stringify(value, null, 2);
export const codeOf = (error: unknown) =>
  error instanceof HubError ? error.code : error instanceof Error ? error.message : String(error);
export const sessionChanged = (error: unknown) => codeOf(error) === "session_changed";
export const bodyOf = (value: unknown): Json => {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("json_object_required");
  return value as Json;
};
