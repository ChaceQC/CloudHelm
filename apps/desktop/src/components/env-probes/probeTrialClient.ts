import { invoke } from "@tauri-apps/api/core";
import { HubError, request } from "../../api";
import type { ProbeSettings, ProbeTrial } from "../../types";

export type ProbeTrialStatus =
  | "idle"
  | "running"
  | "awaiting_result"
  | "passed"
  | "failed"
  | "expired"
  | "error";

export interface ProbeTrialFeedback {
  status: ProbeTrialStatus;
  trial: ProbeTrial | null;
  error: unknown;
  /** 标记该次试跑结果是否尚未通过“保存”正式落盘。 */
  unsaved: boolean;
}

function ackQuietly(generation: string, key: string) {
  try {
    void invoke("hub_ack", { generation, key }).catch(() => {});
  } catch {
    // 非 Tauri 环境忽略本地账本确认
  }
}

function readOptionalText(value: unknown): string | undefined {
  if (typeof value !== "string") return undefined;
  const trimmed = value.trim();
  return trimmed || undefined;
}

function errorFromResultBody(body: Record<string, unknown> | undefined, status: number): HubError {
  const code = readOptionalText(body?.code) ?? `http_${status}`;
  return new HubError(code, status, [], {
    serverMessage: readOptionalText(body?.message),
    hint: readOptionalText(body?.hint),
  });
}

export function deriveTrialStatus(trial: ProbeTrial): ProbeTrialStatus {
  if (trial.result) return trial.result.passed ? "passed" : "failed";
  if (trial.expired) return "expired";
  return "awaiting_result";
}

/**
 * 直接提交一次性试跑请求并在收到响应后确认本地账本，
 * 不写入全局操作回执浮条，避免弹出误导性的“已提交保存健康探针配置”提示。
 */
export async function submitProbeTrialRequest(
  generation: string,
  route: string,
  payload: ProbeSettings,
): Promise<ProbeTrial> {
  const reply = await request(generation, {
    method: "POST",
    route: `${route}/trials`,
    body: payload as unknown as Record<string, unknown>,
    idempotency_key: crypto.randomUUID(),
  });

  if ("rejection" in reply) {
    ackQuietly(generation, reply.rejection.idempotency_key);
    throw new HubError(reply.rejection.code, reply.rejection.status, [], {
      serverMessage: reply.rejection.message ?? readOptionalText(reply.rejection.result?.message),
      hint: reply.rejection.hint ?? readOptionalText(reply.rejection.result?.hint),
    });
  }

  if (reply.receipt) {
    ackQuietly(generation, reply.receipt.idempotency_key);
    if (reply.receipt.status >= 400) {
      throw errorFromResultBody(reply.receipt.result, reply.receipt.status);
    }
    return reply.receipt.result as unknown as ProbeTrial;
  }

  if (reply.status >= 400) {
    throw errorFromResultBody(reply.body, reply.status);
  }
  return reply.body as unknown as ProbeTrial;
}
