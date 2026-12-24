import type { OperationKind } from "./navigation";
import type { Json } from "../types";

export interface ParsedOperationSummary {
  state: string;
  operationId?: string;
  taskId?: string;
  workspaceId?: string;
  environmentId?: string;
  planId?: string;
  buildRunId?: string;
  sourceId?: string;
  baseCommit?: string;
  targetId?: string;
  releaseId?: string;
  action?: string;
  code?: string;
  closure?: string;
  exitCode?: number | null;
  contentVerified?: boolean;
  applicable?: boolean;
  envState?: string;
  environmentRevision?: number;
  acceptedAt?: string;
  observedAt?: string;
  closedAt?: string;
  approvedAt?: string;
}

const asJson = (value: unknown): Json | undefined =>
  value && typeof value === "object" && !Array.isArray(value) ? (value as Json) : undefined;
const asStr = (value: unknown): string | undefined =>
  typeof value === "string" && value.length > 0 ? value : undefined;

export function parseOperationSummary(kind: OperationKind, data: Json): ParsedOperationSummary {
  if (kind === "development") {
    const res = asJson(data.result);
    const obs = asJson(data.observation);
    return {
      state: asStr(data.operation_state) ?? "unknown",
      operationId: asStr(res?.operation_id),
      taskId: asStr(res?.task_id),
      workspaceId: asStr(res?.workspace_id),
      environmentId: asStr(res?.environment_id) ?? asStr(obs?.environment_id),
      action: asStr(res?.action),
      code: asStr(obs?.failure_code) ?? asStr(res?.code),
      envState: asStr(obs?.state),
      acceptedAt: asStr(data.accepted_at),
      closedAt: asStr(data.closed_at),
    };
  }
  if (kind === "build") {
    const rec = asJson(data.record);
    const execObs = asJson(asJson(data.execution)?.observation);
    const content = asJson(data.content);
    return {
      state: asStr(data.state) ?? "unknown",
      operationId: asStr(rec?.operation_id),
      taskId: asStr(rec?.task_id),
      buildRunId: asStr(rec?.build_run_id),
      contentVerified: typeof data.content_verified === "boolean" ? data.content_verified : undefined,
      closure: asStr(execObs?.closure),
      exitCode: typeof execObs?.exit_code === "number" ? execObs.exit_code : null,
      acceptedAt: asStr(rec?.accepted_at),
      observedAt: asStr(execObs?.observed_at) ?? asStr(content?.observed_at),
    };
  }
  if (kind === "workspace") {
    const res = asJson(data.result);
    const reg = asJson(data.registration);
    return {
      state: asStr(data.state) ?? "unknown",
      operationId: asStr(res?.operation_id),
      taskId: asStr(res?.task_id),
      workspaceId: asStr(res?.workspace_id),
      action: asStr(res?.kind) ?? asStr(res?.action),
      code: asStr(res?.code),
      applicable: typeof reg?.applicable === "boolean" ? reg.applicable : undefined,
      acceptedAt: asStr(data.accepted_at),
    };
  }
  if (kind === "source") {
    const src = asJson(data.source);
    const reg = asJson(data.registration);
    return {
      state: asStr(data.state) ?? "unknown",
      operationId: asStr(data.operation_id),
      code: asStr(data.code),
      sourceId: asStr(src?.source_id),
      baseCommit: asStr(src?.base_commit),
      acceptedAt: asStr(data.accepted_at),
      observedAt: asStr(reg?.observed_at),
    };
  }
  const planObj = asJson(data.plan);
  const planVal = asJson(planObj?.value);
  const binding = asJson(planVal?.binding);
  const approval = asJson(data.approval);
  return {
    state: asStr(data.cancellation_status) ?? asStr(data.status) ?? "unknown",
    planId: asStr(planObj?.object_id),
    operationId: asStr(data.operation_id),
    targetId: asStr(binding?.target_id),
    releaseId: asStr(planVal?.release_id),
    environmentRevision: typeof data.environment_revision === "number" ? data.environment_revision : undefined,
    approvedAt: asStr(approval?.approved_at),
  };
}
