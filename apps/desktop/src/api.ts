import { invoke } from "@tauri-apps/api/core";
import { dedupedRead, type DedupedReadOptions } from "./lib/queryCache";
import type {
  ChangePasswordResult,
  Connected,
  HttpReply,
  HubRequest,
  Json,
  Reply,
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
): Promise<Connected> {
  try {
    return await invoke<Connected>("hub_login_password", {
      generation,
      baseUrl,
      username,
      password,
      devLoopback,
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
): Promise<Connected> {
  try {
    return await invoke<Connected>("hub_login_pairing", {
      generation,
      baseUrl,
      pairingCode,
      devLoopback,
    });
  } catch (error) {
    throw parseBridgeError(error, "authentication_failed");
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

export async function logoutSession(forget = false): Promise<string> {
  try {
    return await invoke<string>("hub_logout", { forget });
  } catch (error) {
    throw parseBridgeError(error);
  }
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
