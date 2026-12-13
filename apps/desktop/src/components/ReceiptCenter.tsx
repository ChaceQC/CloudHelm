import { useEffect, useState } from "react";
import type { ReceiptEntry } from "../useHub";
import type { AppNavigation } from "../lib/navigation";
import { buildOperationJump } from "../lib/navigation";
import type { CommandReceipt, Json } from "../types";
import { IconClose, IconReceipt } from "./Icons";
import { Callout, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

function extractFields(receipt: CommandReceipt) {
  const result = receipt.result;
  const body = (result?.task as Json | undefined) ?? result;
  const rejected = receipt.status >= 400;
  return {
    body,
    rejected,
    code: body?.code != null ? String(body.code) : null,
    taskId: body?.task_id != null ? String(body.task_id) : null,
    objectId: body?.object_id != null ? String(body.object_id) : null,
    runId: body?.run_id != null ? String(body.run_id) : null,
    operationId: body?.operation_id != null ? String(body.operation_id) : null,
    entryId: body?.entry_id != null ? String(body.entry_id) : null,
    reviewId: body?.review_id != null ? String(body.review_id) : null,
    reportId: body?.report_id != null ? String(body.report_id) : null,
    completionReportId: body?.completion_report_id != null ? String(body.completion_report_id) : null,
    blockingIds: Array.isArray(body?.blocking_object_ids)
      ? body.blocking_object_ids.map(item => String(item))
      : [],
  };
}

export function ReceiptCenter({
  activeReceipt,
  history,
  open,
  onOpenChange,
  nav,
}: {
  activeReceipt: CommandReceipt | null;
  history: ReceiptEntry[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
  nav: AppNavigation;
}) {
  const [selectedKey, setSelectedKey] = useState<string>("");

  // Auto-select latest receipt when a new one arrives.
  useEffect(() => {
    if (activeReceipt) {
      setSelectedKey(activeReceipt.idempotency_key);
    }
  }, [activeReceipt?.idempotency_key]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onOpenChange(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onOpenChange]);

  const currentEntry = history.find(item => item.receipt.idempotency_key === selectedKey)
    ?? history[0]
    ?? (activeReceipt ? { receipt: activeReceipt, route: "", recordedAt: "" } : null);

  if (!open || !currentEntry) return null;

  const { receipt, route, recordedAt } = currentEntry;
  const fields = extractFields(receipt);

  return (
    <div
      className="ch-drawer-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="命令回执详情"
      onClick={e => { if (e.target === e.currentTarget) onOpenChange(false); }}
    >
      <div className="ch-drawer">
        <div className="ch-modal-head">
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <IconReceipt size={16} />
            <h2 className="ch-modal-title">
              {fields.rejected ? "命令已拒绝" : "命令回执"} · HTTP {receipt.status}
            </h2>
            {receipt.status === 202 && <StatusBadge value="accepted" />}
          </div>
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            onClick={() => onOpenChange(false)}
            aria-label="关闭回执抽屉"
          >
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          {fields.rejected && fields.code && (
            <ErrorNotice code={fields.code} prefix="服务端拒绝" />
          )}

          {receipt.status === 202 && (
            <Callout tone="info" title="HTTP 202 表示请求已可靠接收，不代表业务已完成">
              {fields.runId
                ? "请进入对应任务的「Agent 推进」查看原 Run 的当前推进事实。"
                : fields.operationId
                  ? "请进入「原操作查询」按原 Operation ID 核对当前业务与物理状态。"
                  : "请到对应任务或交付对象页面查看服务端最新业务状态。"}
            </Callout>
          )}

          <KeyValueGrid
            items={[
              {
                label: "命令 ID",
                value: receipt.command_id
                  ? <IdChip value={receipt.command_id} />
                  : <span className="ch-muted">未登记（服务端前置拒绝）</span>,
              },
              { label: "幂等键", value: <IdChip value={receipt.idempotency_key} /> },
              ...(route ? [{ label: "命令路由", value: <span className="ch-code-inline">{route}</span> }] : []),
              ...(recordedAt ? [{ label: "接收时间", value: <TimeText value={recordedAt} /> }] : []),
              ...(fields.code && !fields.rejected ? [{ label: "回执代码", value: <span className="ch-code-inline">{fields.code}</span> }] : []),
              ...(fields.blockingIds.length > 0 ? [{
                label: "阻塞对象",
                value: (
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
                    {fields.blockingIds.map(id => <IdChip key={id} value={id} />)}
                  </div>
                ),
              }] : []),
              ...(fields.taskId ? [{
                label: "关联 Task",
                value: (
                  <IdChip
                    value={fields.taskId}
                    onClick={() => {
                      nav.openTask(fields.taskId!, fields.runId ? "agent" : "overview");
                      onOpenChange(false);
                    }}
                    jumpTitle="跳转到该 Task 详情"
                  />
                ),
              }] : []),
              ...(fields.runId ? [{
                label: "原 Run ID",
                value: (
                  <IdChip
                    value={fields.runId}
                    onClick={fields.taskId ? () => {
                      nav.openTask(fields.taskId!, "agent");
                      onOpenChange(false);
                    } : undefined}
                    jumpTitle="跳转到 Agent 推进查看该 Run"
                  />
                ),
              }] : []),
              ...(fields.operationId ? [{
                label: "原 Operation ID",
                value: (
                  <IdChip
                    value={fields.operationId}
                    onClick={() => {
                      nav.openOperation(buildOperationJump(fields.operationId!, {
                        taskId: fields.taskId ?? undefined,
                        fallback: route.includes("deployment-plans") ? "deployment" : undefined,
                      }));
                      onOpenChange(false);
                    }}
                    jumpTitle="前往原操作查询核对该 Operation"
                  />
                ),
              }] : []),
              ...(fields.objectId ? [{
                label: "关联对象",
                value: (
                  <IdChip
                    value={fields.objectId}
                    onClick={() => {
                      if (route.endsWith("/closeout") && fields.operationId) nav.openOperation(buildOperationJump(fields.operationId));
                      else if (route.includes("deployment-plans")) nav.openPlan(fields.objectId!);
                      else nav.openObject(fields.objectId!);
                      onOpenChange(false);
                    }}
                    jumpTitle="跳转到对应对象详情"
                  />
                ),
              }] : []),
              ...(fields.entryId ? [{
                label: "合并队列条目",
                value: (
                  <IdChip
                    value={fields.entryId}
                    onClick={() => {
                      nav.openMergeQueue(fields.entryId!, fields.taskId ?? undefined);
                      onOpenChange(false);
                    }}
                    jumpTitle="跳转到合并队列查看该条目"
                  />
                ),
              }] : []),
              ...(fields.reviewId ? [{ label: "集成审查 ID", value: <IdChip value={fields.reviewId} /> }] : []),
              ...(fields.reportId ? [{
                label: "正式验收报告",
                value: (
                  <IdChip
                    value={fields.reportId}
                    onClick={fields.taskId ? () => {
                      nav.openVerification(fields.taskId!, fields.reportId!);
                      onOpenChange(false);
                    } : undefined}
                    jumpTitle="跳转到任务的验证报告标签查看"
                  />
                ),
              }] : []),
              ...(fields.completionReportId ? [{
                label: "完成报告 ID",
                value: (
                  <IdChip
                    value={fields.completionReportId}
                    onClick={fields.taskId ? () => {
                      nav.openTask(fields.taskId!, "overview");
                      onOpenChange(false);
                    } : undefined}
                  />
                ),
              }] : []),
            ]}
          />

          <JsonDrawer value={receipt.result} title="Hub 原始回执 JSON" />

          {history.length > 1 && (
            <div className="ch-section">
              <div className="ch-section-head">
                <h3 className="ch-section-title">本会话近期回执 ({history.length})</h3>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {history.map(item => {
                  const isSel = item.receipt.idempotency_key === receipt.idempotency_key;
                  const isRej = item.receipt.status >= 400;
                  return (
                    <button
                      key={item.receipt.idempotency_key}
                      type="button"
                      className={`ch-history-item`}
                      style={isSel ? { borderColor: "var(--accent)", background: "var(--accent-soft)" } : undefined}
                      onClick={() => setSelectedKey(item.receipt.idempotency_key)}
                    >
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                        <strong style={{ fontSize: 12, color: isRej ? "var(--danger-fg)" : "var(--text-primary)" }}>
                          HTTP {item.receipt.status} · {item.route || item.receipt.command_id}
                        </strong>
                        <TimeText value={item.recordedAt} />
                      </div>
                      <span className="ch-mono ch-muted" style={{ fontSize: 11 }}>
                        {item.receipt.command_id || "服务端前置拒绝（无 command_id）"}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export function ReceiptStatusPill({
  receipt,
  count,
  onClick,
}: {
  receipt: CommandReceipt | null;
  count: number;
  onClick: () => void;
}) {
  if (!receipt && count === 0) return null;
  const rejected = !!receipt && receipt.status >= 400;
  const accepted = !!receipt && receipt.status === 202;
  const body = receipt ? ((receipt.result?.task as Json | undefined) ?? receipt.result) : null;
  const code = body?.code ? String(body.code) : "";

  return (
    <button
      type="button"
      className={`ch-receipt-pill ${rejected ? "rejected" : accepted ? "accepted" : ""}`}
      onClick={onClick}
      title="点击展开命令回执详情与本会话回执记录"
    >
      <IconReceipt size={12} />
      <span className="ch-receipt-pill-text">
        {receipt
          ? `${rejected ? "命令已拒绝" : accepted ? "已接收 (202)" : `回执 HTTP ${receipt.status}`}${code ? ` · ${code}` : ""}`
          : `历史回执 (${count})`}
      </span>
    </button>
  );
}
