import { read } from "../api";
import type { ProjectOperationDetailView } from "../types";
import {
  extractOperationId, isTerminalOperationState,
  type OperationStatusSnapshot, type ReceiptEntry,
} from "./types";

export function hasOpenTrackedOperations(history: readonly ReceiptEntry[]): boolean {
  return history.some(entry => {
    if (entry.receipt.status >= 400) return false;
    const opId = entry.operationId ?? extractOperationId(entry.receipt.result);
    return Boolean(opId && !isTerminalOperationState(entry.operationStatus?.state));
  });
}

export async function fetchReceiptOperationUpdates(params: {
  generation: string;
  defaultProjectId: string;
  history: readonly ReceiptEntry[];
  force?: boolean;
  now: () => number;
  isCurrent: () => boolean;
}): Promise<Map<string, OperationStatusSnapshot>> {
  const { generation, defaultProjectId, history, force, now, isCurrent } = params;
  const targets = new Map<string, { projectId: string; operationId: string }>();

  for (const entry of history) {
    if (entry.receipt.status >= 400) continue;
    const opId = entry.operationId ?? extractOperationId(entry.receipt.result);
    const pid = entry.projectId || defaultProjectId;
    if (!opId || !pid) continue;
    if (!force && isTerminalOperationState(entry.operationStatus?.state)) continue;
    targets.set(`${pid}\0${opId}`, { projectId: pid, operationId: opId });
  }

  const updates = new Map<string, OperationStatusSnapshot>();
  if (targets.size === 0) return updates;

  await Promise.all(Array.from(targets.values()).map(async ({ projectId, operationId }) => {
    try {
      const route = `/api/projects/${encodeURIComponent(projectId)}/operations/${encodeURIComponent(operationId)}`;
      const detail = await read<ProjectOperationDetailView>(generation, route, { force: Boolean(force) });
      if (!isCurrent() || !detail?.summary) return;
      updates.set(operationId, {
        operation_id: detail.summary.operation_id,
        state: detail.summary.state,
        code: detail.summary.code,
        summary: detail.summary.summary,
        updated_at: detail.summary.updated_at,
        checked_at: new Date(now()).toISOString(),
      });
    } catch {
      // 个别非项目级或权限受限操作静默跳过
    }
  }));

  return updates;
}
