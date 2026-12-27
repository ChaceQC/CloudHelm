import type { IncidentResponseItemView, RestartOperationView, RestartStatus } from "../../types";

export const RESTART_STATUS_LABELS: Record<RestartStatus, string> = {
  pending: "待审批",
  approved: "已批准，等待节点执行",
  expired: "已过期",
  invalidated: "计划已失效",
  issued: "已发执行许可，等待节点上报",
  unknown: "结果待核对",
  succeeded: "已执行完成",
  not_started: "未开始重启",
};

export const RESTART_SERVICE_STATE_LABELS: Record<string, string> = {
  running: "运行中",
  stopped: "已停止",
  completed: "已完成",
};

/**
 * 统一终态判定：确保顶栏、重启列表与重启计划详情子标签对同一重启操作保持一致，
 * 一旦操作本体、节点结果或处置时间线已确认 succeeded，立即判定为 succeeded（已执行完成）。
 */
export function resolveRestartStatus(
  op: Pick<RestartOperationView, "status" | "result">,
  liveResponseStatus?: string | null,
): RestartStatus {
  if (
    op.status === "succeeded"
    || op.result?.status === "succeeded"
    || liveResponseStatus === "succeeded"
  ) {
    return "succeeded";
  }
  if (op.status === "not_started" || op.result?.status === "not_started") {
    return "not_started";
  }
  if (op.result?.status === "unknown") {
    return "unknown";
  }
  return op.status;
}

export function findRestartLiveStatus(
  operationId: string,
  responses?: IncidentResponseItemView[],
): string | null {
  if (!responses?.length) return null;
  const hit = responses.find(
    item => item.target_kind === "restart_operation" && item.target_id === operationId,
  );
  return hit?.live_status ?? null;
}
