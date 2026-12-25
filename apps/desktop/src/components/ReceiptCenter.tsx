import { useCallback, useEffect, useState } from "react";
import type { CommandFeedback, ReceiptEntry } from "../useHub";
import type { AppNavigation } from "../lib/navigation";
import { buildOperationJump } from "../lib/navigation";
import { describeRouteAction, describeRouteResult } from "../lib/routeLabels";
import { explainCode } from "../lib/status";
import type { CommandReceipt, Json } from "../types";
import { IconAlert, IconCheck, IconChevronDown, IconClose, IconInfo, IconReceipt } from "./Icons";
import { useBackdropGuard, useOverlayLayer } from "./ModalShell";
import {
  Callout, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge, TimeText, useHasInlineError,
} from "./Primitives";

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

  useEffect(() => {
    if (activeReceipt) {
      setSelectedKey(activeReceipt.idempotency_key);
    }
  }, [activeReceipt?.idempotency_key]);

  const closeDrawer = useCallback(() => onOpenChange(false), [onOpenChange]);
  const currentEntry = history.find(item => item.receipt.idempotency_key === selectedKey)
    ?? history[0]
    ?? (activeReceipt ? { receipt: activeReceipt, route: "", method: "POST", recordedAt: "" } : null);

  const isOpen = open && Boolean(currentEntry);
  useOverlayLayer(isOpen, closeDrawer);
  const backdrop = useBackdropGuard(closeDrawer, isOpen);

  if (!open) return null;

  if (!currentEntry) {
    return (
      <div
        className="ch-drawer-backdrop"
        role="dialog"
        aria-modal="true"
        aria-label="操作历史"
        onMouseDown={backdrop.onMouseDown}
        onMouseUp={backdrop.onMouseUp}
      >
        <div className="ch-drawer">
          <div className="ch-modal-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <IconReceipt size={16} />
              <h2 className="ch-modal-title">操作历史</h2>
            </div>
            <button
              type="button"
              className="ch-btn ch-btn-ghost ch-btn-icon"
              onClick={closeDrawer}
              aria-label="关闭操作历史抽屉"
            >
              <IconClose size={15} />
            </button>
          </div>
          <div className="ch-modal-body">
            <p className="ch-muted">本会话还没有提交过写操作。</p>
          </div>
        </div>
      </div>
    );
  }

  const { receipt, route, method, recordedAt } = currentEntry;
  const fields = extractFields(receipt);
  const actions = route.includes("/github-actions/");
  const actionLabel = describeRouteAction(route, method);

  const relatedItems = [
    ...(recordedAt ? [{ label: "时间", value: <TimeText value={recordedAt} /> }] : []),
    ...(fields.blockingIds.length > 0 ? [{
      label: "阻塞对象",
      value: (
        <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }}>
          {fields.blockingIds.map(id => <IdChip key={id} value={id} />)}
        </div>
      ),
    }] : []),
    ...(fields.taskId ? [{
      label: "关联任务",
      value: (
        <IdChip
          value={fields.taskId}
          onClick={() => {
            nav.openTask(fields.taskId!, fields.runId ? "agent" : "overview");
            onOpenChange(false);
          }}
          jumpTitle="跳转到该任务详情"
        />
      ),
    }] : []),
    ...(fields.runId ? [{
      label: actions ? "GitHub Run" : "Agent Run",
      value: (
        <IdChip
          value={fields.runId}
          onClick={!actions && fields.taskId ? () => {
            nav.openTask(fields.taskId!, "agent");
            onOpenChange(false);
          } : undefined}
          jumpTitle={!actions && fields.taskId ? "跳转到 Agent 推进查看" : undefined}
        />
      ),
    }] : []),
    ...(fields.operationId ? [{
      label: "后台操作",
      value: (
        <IdChip
          value={fields.operationId}
          onClick={() => {
            if (actions) nav.openActions(fields.operationId!);
            else nav.openOperation(buildOperationJump(fields.operationId!, {
              taskId: fields.taskId ?? undefined,
              fallback: route.includes("deployment-plans") ? "deployment" : undefined,
            }));
            onOpenChange(false);
          }}
          jumpTitle={actions ? "前往 GitHub Actions 查看" : "核对该操作状态"}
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
          jumpTitle="查看对象详情"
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
          jumpTitle="跳转到合并队列查看"
        />
      ),
    }] : []),
    ...(fields.reviewId ? [{ label: "审查记录", value: <IdChip value={fields.reviewId} /> }] : []),
    ...(fields.reportId ? [{
      label: "正式验收报告",
      value: (
        <IdChip
          value={fields.reportId}
          onClick={fields.taskId ? () => {
            nav.openVerification(fields.taskId!, fields.reportId!);
            onOpenChange(false);
          } : undefined}
          jumpTitle="跳转到验收报告查看"
        />
      ),
    }] : []),
    ...(fields.completionReportId ? [{
      label: "完成报告",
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
  ];

  return (
    <div
      className="ch-drawer-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="操作历史"
      onMouseDown={backdrop.onMouseDown}
      onMouseUp={backdrop.onMouseUp}
    >
      <div className="ch-drawer">
        <div className="ch-modal-head">
          <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
            <IconReceipt size={16} />
            <h2 className="ch-modal-title" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {actionLabel}
            </h2>
            <StatusBadge
              value={fields.rejected ? "failed" : receipt.status === 202 ? "accepted" : "succeeded"}
              domain="operation"
              label={fields.rejected ? "未通过" : receipt.status === 202 ? "处理中" : "已完成"}
            />
          </div>
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            onClick={closeDrawer}
            aria-label="关闭操作历史抽屉"
          >
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          {fields.rejected && fields.code && (
            <ErrorNotice code={fields.code} prefix="服务端拒绝" />
          )}

          {receipt.status === 202 && (
            <Callout tone="info" title="请求已提交，后台正在处理">
              完成后页面会自动更新状态。
            </Callout>
          )}

          {relatedItems.length > 0 && <KeyValueGrid items={relatedItems} />}

          {history.length > 1 && (
            <div className="ch-section">
              <div className="ch-section-head">
                <h3 className="ch-section-title">本会话操作历史 ({history.length})</h3>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {history.map(item => {
                  const isSel = item.receipt.idempotency_key === receipt.idempotency_key;
                  const isRej = item.receipt.status >= 400;
                  const isAcc = item.receipt.status === 202;
                  const itemLabel = describeRouteAction(item.route, item.method);
                  return (
                    <button
                      key={item.receipt.idempotency_key}
                      type="button"
                      className="ch-history-item"
                      style={isSel ? { borderColor: "var(--accent)", background: "var(--accent-soft)" } : undefined}
                      onClick={() => setSelectedKey(item.receipt.idempotency_key)}
                    >
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                        <strong style={{ fontSize: 12, color: isRej ? "var(--danger-fg)" : "var(--text-primary)" }}>
                          {itemLabel}
                        </strong>
                        <StatusBadge
                          value={isRej ? "failed" : isAcc ? "accepted" : "succeeded"}
                          domain="operation"
                          label={isRej ? "未通过" : isAcc ? "处理中" : "已完成"}
                        />
                      </div>
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                        <span className="ch-muted" style={{ fontSize: 12 }}>
                          {isRej ? (explainCode(String(item.receipt.result?.code ?? "")).title || "请求被拒绝") : "已记录"}
                        </span>
                        <TimeText value={item.recordedAt} relativeOnly />
                      </div>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <details className="ch-disclosure">
            <summary>
              <span>技术详情</span>
              <IconChevronDown size={14} />
            </summary>
            <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <KeyValueGrid
                items={[
                  { label: "HTTP 状态码", value: <span className="ch-mono">{receipt.status}</span> },
                  {
                    label: "请求 ID",
                    value: receipt.command_id
                      ? <IdChip value={receipt.command_id} />
                      : <span className="ch-muted">无（前置拒绝）</span>,
                  },
                  { label: "幂等键", value: <IdChip value={receipt.idempotency_key} /> },
                  ...(route ? [{ label: "请求路由", value: <span className="ch-code-inline">{method ? `${method} ` : ""}{route}</span> }] : []),
                  ...(fields.code ? [{ label: "返回代码", value: <span className="ch-code-inline">{fields.code}</span> }] : []),
                ]}
              />
              <JsonDrawer value={receipt.result} title="Hub 原始响应 JSON" />
            </div>
          </details>
        </div>
      </div>
    </div>
  );
}

export function ReceiptToast({
  feedback,
  open,
  onDismiss,
  onOpenDrawer,
  nav,
}: {
  feedback: CommandFeedback | null;
  open: boolean;
  onDismiss: () => void;
  onOpenDrawer: () => void;
  nav: AppNavigation;
}) {
  const [hovered, setHovered] = useState(false);
  const receipt = feedback?.receipt ?? null;
  const fields = receipt ? extractFields(receipt) : null;
  const hasInlineSameError = useHasInlineError(fields?.rejected ? fields.code : null);

  const shouldSuppress = Boolean(
    fields?.rejected && (feedback?.suppressErrorToast || hasInlineSameError),
  );

  useEffect(() => {
    if (!open || !receipt || receipt.status >= 400 || hovered) return;
    const timer = setTimeout(onDismiss, 3500);
    return () => clearTimeout(timer);
  }, [open, feedback?.seq, receipt?.status, hovered, onDismiss]);

  if (!open || !feedback || !receipt || !fields || shouldSuppress) return null;

  const { route, method } = feedback;
  const actions = route.includes("/github-actions/");
  const tone = fields.rejected ? "rejected" : receipt.status === 202 ? "accepted" : "success";
  const explained = fields.code ? explainCode(fields.code) : null;
  const baseTitle = describeRouteResult(route, receipt.status, method);
  const title = fields.rejected && explained && explained.title !== fields.code
    ? `${baseTitle} · ${explained.title}`
    : baseTitle;

  const desc = fields.rejected
    ? (explained?.hint ?? "可查看详情了解具体原因。")
    : actions ? "可在 GitHub Actions 中查看运行进度。"
    : fields.runId
      ? "后台正在执行，进度会自动更新。"
      : fields.operationId
        ? "后台正在执行，结果会自动同步。"
        : "状态已更新。";

  const jumpAction = actions && fields.operationId
    ? { label: "查看运行", run: () => nav.openActions(fields.operationId!) }
    : fields.entryId
      ? { label: "查看合并队列", run: () => nav.openMergeQueue(fields.entryId!, fields.taskId ?? undefined) }
      : fields.reportId && fields.taskId
        ? { label: "查看验收报告", run: () => nav.openVerification(fields.taskId!, fields.reportId!) }
        : fields.runId && fields.taskId
          ? { label: "查看 Agent 推进", run: () => nav.openTask(fields.taskId!, "agent") }
          : fields.operationId
            ? {
              label: "核对进度",
              run: () => nav.openOperation(buildOperationJump(fields.operationId!, {
                taskId: fields.taskId ?? undefined,
                fallback: route.includes("deployment-plans") ? "deployment" : undefined,
              })),
            }
            : null;

  return (
    <div
      className={`ch-toast-wrap ${fields.rejected ? "is-error" : ""}`}
      role={fields.rejected ? "alert" : "status"}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
    >
      <div className={`ch-toast ${tone}`}>
        <div className="ch-toast-head">
          <div className="ch-toast-title">
            {fields.rejected ? (
              <IconAlert size={14} style={{ color: "var(--danger-fg)", flexShrink: 0 }} />
            ) : receipt.status === 202 ? (
              <IconInfo size={14} style={{ color: "var(--info-fg)", flexShrink: 0 }} />
            ) : (
              <IconCheck size={14} style={{ color: "var(--success-fg)", flexShrink: 0 }} />
            )}
            <span>{title}</span>
          </div>
          <button
            type="button"
            className="ch-btn ch-btn-ghost ch-btn-icon"
            style={{ width: 22, height: 22 }}
            onClick={onDismiss}
            aria-label="关闭提示"
          >
            <IconClose size={13} />
          </button>
        </div>
        <div className="ch-toast-desc">{desc}</div>
        {(jumpAction || fields.rejected) && (
          <div className="ch-toast-actions">
            {jumpAction && (
              <button
                type="button"
                className="ch-btn ch-btn-sm ch-btn-primary"
                onClick={() => { jumpAction.run(); onDismiss(); }}
              >
                {jumpAction.label}
              </button>
            )}
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => { onDismiss(); onOpenDrawer(); }}
            >
              查看详情
            </button>
          </div>
        )}
      </div>
    </div>
  );
}

export function ReceiptStatusPill({
  receipt,
  count,
  pendingCount,
  onClick,
}: {
  receipt: CommandReceipt | null;
  count: number;
  pendingCount: number;
  onClick: () => void;
}) {
  const hasFailed = Boolean(receipt && receipt.status >= 400);
  const hasPending = pendingCount > 0;
  const dotTone = hasFailed ? "danger" : hasPending ? "warn" : null;

  return (
    <button
      type="button"
      className="ch-statusbar-btn ch-history-trigger"
      onClick={onClick}
      disabled={count === 0 && !receipt}
      title={
        hasFailed
          ? "最近一次操作未通过，点击查看操作历史"
          : hasPending
            ? `有 ${pendingCount} 项操作待核对，点击查看操作历史`
            : count > 0
              ? `查看本会话操作历史（共 ${count} 条）`
              : "暂无本会话操作记录"
      }
      aria-label="操作历史"
    >
      <IconReceipt size={13} />
      <span>操作历史</span>
      {dotTone && <span className={`ch-statusbar-dot ${dotTone}`} aria-hidden="true" />}
    </button>
  );
}
