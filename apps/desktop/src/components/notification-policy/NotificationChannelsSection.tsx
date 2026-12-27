import { useState } from "react";
import { formatDuration } from "../../lib/format";
import {
  NOTIFICATION_CHANNEL_TYPE_LABELS,
  NOTIFICATION_SIGNING_MODE_LABELS,
} from "../../lib/status";
import type { NotificationChannelView, NotificationTestResult } from "../../types";
import type { Hub } from "../../useHub";
import { ConfirmDialog } from "../ConfirmDialog";
import { IconBell, IconPlus, IconTrash } from "../Icons";
import { ActionButton, Callout, ErrorNotice, StatusBadge, TimeText } from "../Primitives";
import { resolveNotificationError } from "./useNotificationPolicy";

function formatTestDetail(detail: string): { title?: string; text: string; isPrivateBlocked: boolean } {
  const trimmed = detail.trim();
  if (!trimmed) return { text: "对方未返回更多说明。", isPrivateBlocked: false };
  if (/^[a-zA-Z][a-zA-Z0-9_.:/-]{1,95}$/.test(trimmed)) {
    const resolved = resolveNotificationError(trimmed);
    return {
      title: resolved.title,
      text: resolved.hint ?? resolved.title,
      isPrivateBlocked: resolved.isPrivateNetworkForbidden,
    };
  }
  return {
    text: trimmed,
    isPrivateBlocked: trimmed.includes("url_private_network_forbidden"),
  };
}

export function NotificationChannelsSection({
  hub,
  channels,
  channelsConfigured,
  canManage,
  queryError,
  refreshError,
  onReload,
  testingId,
  testResults,
  testErrors,
  deletingChannel,
  deletingBusy,
  onOpenCreate,
  onOpenEdit,
  onSendTest,
  onRequestDelete,
  onCancelDelete,
  onConfirmDelete,
}: {
  hub: Hub;
  channels: NotificationChannelView[];
  channelsConfigured: boolean;
  canManage: boolean;
  queryError: string;
  refreshError: string;
  onReload: () => void;
  testingId: string;
  testResults: Record<string, NotificationTestResult>;
  testErrors: Record<string, unknown>;
  deletingChannel: NotificationChannelView | null;
  deletingBusy: boolean;
  onOpenCreate: () => void;
  onOpenEdit: (channel: NotificationChannelView) => void;
  onSendTest: (channel: NotificationChannelView) => Promise<void>;
  onRequestDelete: (channel: NotificationChannelView) => void;
  onCancelDelete: () => void;
  onConfirmDelete: (channel: NotificationChannelView) => Promise<{ ok: boolean; error?: unknown }>;
}) {
  const [deleteError, setDeleteError] = useState<unknown>(null);

  const handleConfirmDelete = async () => {
    if (!deletingChannel || deletingBusy) return;
    setDeleteError(null);
    const res = await onConfirmDelete(deletingChannel);
    if (!res.ok && res.error) setDeleteError(res.error);
  };

  const resolvedDeleteError = deleteError ? resolveNotificationError(deleteError) : null;

  return (
    <section className="ch-card">
      <div className="ch-section-head ch-row-wrap">
        <div className="ch-row">
          <IconBell size={15} />
          <h4 className="ch-section-title">告警通知渠道（{channels.length}）</h4>
          <StatusBadge
            value={channelsConfigured ? "configured" : "missing"}
            label={channelsConfigured ? "已配置可用渠道" : "未配置渠道"}
          />
        </div>
        {canManage && (
          <ActionButton
            size="sm"
            variant="primary"
            disabled={!hub.writable}
            disabledReason={hub.whyCannot()}
            onClick={onOpenCreate}
          >
            <IconPlus size={12} />
            <span>添加告警渠道</span>
          </ActionButton>
        )}
      </div>

      {queryError && (
        <ErrorNotice
          code={queryError}
          prefix="查询告警渠道失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={onReload}>重试</button>}
        />
      )}
      {refreshError && (
        <ErrorNotice
          tone="warn"
          code={refreshError}
          prefix="后台刷新告警渠道失败（仍显示上次结果）"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={onReload}>重试</button>}
        />
      )}

      {channels.length === 0 ? (
        <p className="ch-muted">
          尚未配置告警渠道。支持 Webhook、Slack、飞书、钉钉、企业微信和 SMTP 邮件，配置后即可自动推送故障通知。
        </p>
      ) : (
        <div className="ch-stack-sm">
          {channels.map(ch => {
            const test = testResults[ch.channel_id];
            const rawTestErr = testErrors[ch.channel_id];
            const resolvedTestErr = rawTestErr ? resolveNotificationError(rawTestErr) : null;
            const parsedTestDetail = test && !test.delivered ? formatTestDetail(test.detail) : null;

            return (
              <div key={ch.channel_id} className="ch-card-subtle">
                <div className="ch-section-head ch-row-wrap">
                  <div className="ch-row ch-row-wrap">
                    <strong>{ch.name}</strong>
                    <span className="ch-code-tag">{NOTIFICATION_CHANNEL_TYPE_LABELS[ch.channel_type]}</span>
                    <StatusBadge value={ch.enabled ? "passed" : "disabled"} label={ch.enabled ? "已启用" : "已停用"} />
                    {ch.has_secret && <span className="ch-code-tag">已加密保存密钥</span>}
                    {ch.allow_private_network && <span className="ch-code-tag">允许内网</span>}
                  </div>
                  {canManage && (
                    <div className="ch-btn-group">
                      <ActionButton
                        size="sm"
                        disabled={testingId === ch.channel_id || !hub.generation}
                        onClick={() => { void onSendTest(ch); }}
                      >
                        {testingId === ch.channel_id ? "测试发送中…" : "发送测试通知"}
                      </ActionButton>
                      <ActionButton
                        size="sm"
                        disabled={!hub.writable || deletingBusy}
                        disabledReason={hub.whyCannot()}
                        onClick={() => onOpenEdit(ch)}
                      >
                        编辑
                      </ActionButton>
                      <ActionButton
                        size="sm"
                        variant="danger"
                        disabled={!hub.writable || deletingBusy}
                        disabledReason={hub.whyCannot()}
                        onClick={() => {
                          setDeleteError(null);
                          onRequestDelete(ch);
                        }}
                      >
                        <IconTrash size={12} />
                        <span>删除</span>
                      </ActionButton>
                    </div>
                  )}
                </div>

                <div className="ch-row ch-row-wrap ch-field-hint">
                  {ch.channel_type === "email_smtp" ? (
                    <>
                      <span className="ch-mono">{ch.smtp_host}:{ch.smtp_port}{ch.smtp_use_tls ? " (TLS)" : ""}</span>
                      <span>发件人 {ch.smtp_from}</span>
                      <span>收件人 {ch.smtp_to.join("、")}</span>
                    </>
                  ) : (
                    <>
                      <span className="ch-mono">{ch.target_url_display ?? "—"}</span>
                      {ch.signing_mode !== "none" && (
                        <span>签名 {NOTIFICATION_SIGNING_MODE_LABELS[ch.signing_mode]}</span>
                      )}
                      {ch.auth_header_name && <span>鉴权头 {ch.auth_header_name}</span>}
                    </>
                  )}
                  <span>超时 {formatDuration(ch.timeout_seconds)} · 重试 {ch.max_retries} 次</span>
                </div>

                {resolvedTestErr && (
                  <Callout
                    tone="danger"
                    title={`测试通知发送失败：${resolvedTestErr.title}`}
                    action={resolvedTestErr.isPrivateNetworkForbidden && canManage ? (
                      <ActionButton size="sm" onClick={() => onOpenEdit(ch)}>
                        编辑并开启允许内网
                      </ActionButton>
                    ) : undefined}
                  >
                    {resolvedTestErr.hint ?? "请检查渠道配置和网络连通性后重试。"}
                  </Callout>
                )}

                {test && (
                  <Callout
                    tone={test.delivered ? "success" : "danger"}
                    title={
                      test.delivered
                        ? "测试通知已送达"
                        : parsedTestDetail?.title
                          ? `测试通知发送失败：${parsedTestDetail.title}`
                          : "测试通知发送失败"
                    }
                    action={parsedTestDetail?.isPrivateBlocked && canManage ? (
                      <ActionButton size="sm" onClick={() => onOpenEdit(ch)}>
                        编辑并开启允许内网
                      </ActionButton>
                    ) : undefined}
                  >
                    {test.status_code != null && <span>HTTP {test.status_code} · </span>}
                    <span>{parsedTestDetail ? parsedTestDetail.text : test.detail}</span>
                    <span> · <TimeText value={test.tested_at} /></span>
                  </Callout>
                )}
              </div>
            );
          })}
        </div>
      )}

      <ConfirmDialog
        open={Boolean(deletingChannel)}
        title={`删除告警渠道「${deletingChannel?.name ?? ""}」？`}
        confirmLabel="确认删除"
        busy={deletingBusy}
        description={
          <div className="ch-form-stack">
            <p className="ch-muted">删除后该渠道将停止发送告警，且关联的加密密钥会被一并移除。</p>
            {resolvedDeleteError && (
              <Callout tone="danger" title={`删除告警渠道失败：${resolvedDeleteError.title}`}>
                {resolvedDeleteError.hint ?? "请稍后重试。"}
              </Callout>
            )}
          </div>
        }
        onCancel={() => {
          if (!deletingBusy) {
            setDeleteError(null);
            onCancelDelete();
          }
        }}
        onConfirm={() => { void handleConfirmDelete(); }}
      />
    </section>
  );
}
