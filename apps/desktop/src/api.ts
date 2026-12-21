import { invoke } from "@tauri-apps/api/core";
import type { HttpReply, HubRequest, Json, Reply } from "./types";

export class HubError extends Error {
  constructor(public code: string, public status = 0, public blockingObjects: string[] = []) { super(code); }
}

export function request(generation: string, input: HubRequest & { method: "GET" }): Promise<HttpReply>;
export function request(generation: string, input: HubRequest): Promise<Reply>;
export async function request(generation: string, input: HubRequest): Promise<Reply> {
  try { return await invoke<Reply>("hub_request", { generation, request: input }); }
  catch (error) { throw new HubError(typeof error === "string" ? error : "hub_unavailable"); }
}

export async function read<T>(generation: string, route: string): Promise<T> {
  const reply = await request(generation, { method: "GET", route });
  if (reply.status !== 200) throw new HubError(String(reply.body.code ?? "query_failed"), reply.status,
    Array.isArray(reply.body.blocking_object_ids) ? reply.body.blocking_object_ids : []);
  return reply.body as T;
}

export async function postRead<T>(generation: string, route: string, body: Json): Promise<T> {
  const reply = await request(generation, { method: "POST", route, body });
  if ("rejection" in reply) {
    throw new HubError(reply.rejection.code, reply.rejection.status);
  }
  if (reply.receipt) {
    if (reply.receipt.status < 200 || reply.receipt.status >= 300) {
      throw new HubError(String(reply.receipt.result?.code ?? "query_failed"), reply.receipt.status);
    }
    return reply.receipt.result as T;
  }
  if (reply.status < 200 || reply.status >= 300) {
    throw new HubError(String(reply.body?.code ?? "query_failed"), reply.status);
  }
  return reply.body as T;
}

export async function submitSecret<T>(generation: string, route: string, body: Json): Promise<T> {
  let reply: { status: number; body: Json };
  try {
    reply = await invoke<{ status: number; body: Json }>("hub_submit_secret", { generation, route, body });
  } catch (error) {
    throw new HubError(typeof error === "string" ? error : "hub_unavailable");
  }
  if (reply.status < 200 || reply.status >= 300) {
    throw new HubError(String(reply.body?.code ?? "secret_submit_failed"), reply.status);
  }
  return reply.body as T;
}

export const objectPath = (project: string, kind: string, id: string) =>
  `/api/projects/${encodeURIComponent(project)}/${kind}/${encodeURIComponent(id)}`;
export const taskPath = (id: string) => `/api/tasks/${encodeURIComponent(id)}`;
export const stringify = (value: unknown) => JSON.stringify(value, null, 2);
export const codeOf = (error: unknown) => error instanceof Error ? error.message : String(error);
export const sessionChanged = (error: unknown) => codeOf(error) === "session_changed";
export const bodyOf = (value: unknown): Json => {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("json_object_required");
  return value as Json;
};
