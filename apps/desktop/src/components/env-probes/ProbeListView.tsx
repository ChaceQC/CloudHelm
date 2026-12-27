import { useState } from "react";
import { formatDuration } from "../../lib/format";
import { PROBE_GAP_REASON_LABELS, PROBE_SOURCE_LABELS } from "../../lib/status";
import type { ProbeEntryView, ProbeSettings } from "../../types";
import type { Hub } from "../../useHub";
import { ConfirmDialog } from "../ConfirmDialog";
import { IconTrash } from "../Icons";
import { ActionButton, Callout, KeyValueGrid, StatusBadge, TimeText } from "../Primitives";
import { ProbeEditorForm } from "./ProbeEditorForm";
import { formatProbeError, resultText, settingsText, trialResultHeadline } from "./probeUtils";
import type { ProbeTrialFeedback } from "./useEnvironmentProbes";

export function ProbeListView({
  hub,
  entries,
  canManage,
  serviceOptions,
  editingKey,
  trialBySlot,
  busySlots,
  cardErrors,
  onSetEditingKey,
  onSaveProbe,
  onTrialProbe,
  onToggleEnabled,
  onDeleteProbe,
  onRefresh,
}: {
  hub: Hub;
  entries: ProbeEntryView[];
  canManage: boolean;
  serviceOptions: string[];
  editingKey: string | null;
  trialBySlot: Record<string, ProbeTrialFeedback>;
  busySlots: Record<string, string>;
  cardErrors: Record<string, unknown>;
  onSetEditingKey: (key: string | null) => void;
  onSaveProbe: (slotKey: string, payload: ProbeSettings) => Promise<{ ok: boolean; error?: unknown }>;
  onTrialProbe: (slotKey: string, payload: ProbeSettings) => Promise<{ ok: boolean; error?: unknown }>;
  onToggleEnabled: (entry: ProbeEntryView) => Promise<void>;
  onDeleteProbe: (probeKey: string) => Promise<{ ok: boolean; error?: unknown }>;
  onRefresh: () => void;
}) {
  const [deletingKey, setDeletingKey] = useState<string | null>(null);
  const [deleteError, setDeleteError] = useState<unknown>(null);

  if (entries.length === 0) {
    return (
      <div className="ch-card-subtle">
        <span className="ch-muted">
          当前环境还没有配置探针，点击右上角「新增探针」可为任意服务配置 HTTP 或 TCP 巡检。
        </span>
      </div>
    );
  }

  const handleConfirmDelete = async () => {
    if (!deletingKey) return;
    setDeleteError(null);
    const res = await onDeleteProbe(deletingKey);
    if (res.ok) {
      setDeletingKey(null);
    } else if (res.error) {
      setDeleteError(res.error);
    }
  };

  const deletingBusy = Boolean(deletingKey && busySlots[deletingKey] === "delete");
  const resolvedDeleteError = deleteError ? formatProbeError(deleteError) : null;

  return (
    <div className="ch-stack">
      {entries.map(entry => {
        const { probe_key, source, policy, trial, latest, coverage, available } = entry;
        const settings = policy?.settings ?? trial?.settings;
        const gapReason = entry.gap_reason ?? latest?.gap_reason ?? null;
        const samplerError = entry.last_sampler_error ?? latest?.sampler_error ?? null;
        const consecutiveGaps = entry.consecutive_gaps ?? 0;
        const hasGapOrSamplerIssue = Boolean(
          gapReason || entry.last_gap_at || consecutiveGaps > 0 || samplerError || latest?.gap_before,
        );
        const gapBadge = gapReason === "node_unreachable"
          ? { value: "warn", label: "节点失联" }
          : gapReason === "sampler_error" || Boolean(samplerError)
            ? { value: "failed", label: "采样器异常" }
            : gapReason
              ? { value: "stale", label: PROBE_GAP_REASON_LABELS[gapReason] ?? "存在漏采" }
              : consecutiveGaps > 0 || latest?.gap_before
                ? { value: "stale", label: "存在漏采" }
                : null;
        const gapTitle = gapReason === "node_unreachable"
          ? "目标节点失联导致漏采"
          : gapReason === "sampler_error" || Boolean(samplerError)
            ? "采样器执行异常"
            : gapReason
              ? `采样缺口 · ${PROBE_GAP_REASON_LABELS[gapReason] ?? gapReason}`
              : "检测到采样缺口";
        const gapTone = gapReason === "sampler_error" || Boolean(samplerError) ? "danger" : "warn";

        const busyKind = busySlots[probe_key];
        const anyBusy = Boolean(busyKind);
        const isEditing = editingKey === probe_key;
        const slotTrial = trialBySlot[probe_key];
        const cardError = cardErrors[probe_key] ? formatProbeError(cardErrors[probe_key]) : null;

        return (
          <div className="ch-card" key={probe_key}>
            <div className="ch-section-head ch-row-wrap">
              <div className="ch-row ch-row-wrap">
                <h4 className="ch-section-title ch-mono">{probe_key}</h4>
                <span className="ch-code-tag">{PROBE_SOURCE_LABELS[source] ?? source}</span>
                {!policy && trial && <StatusBadge value="warn" label="仅试跑 · 未保存" />}
                {policy && !policy.settings.enabled && <StatusBadge value="disabled" label="已停用" />}
                {!available ? (
                  <StatusBadge value="missing" label="入口未就绪" />
                ) : coverage === "stale" ? (
                  <StatusBadge value="stale" label="结果已过期" />
                ) : latest ? (
                  <StatusBadge
                    value={latest.result.passed ? "passed" : "failed"}
                    label={latest.result.passed ? "探测通过" : "探测失败"}
                  />
                ) : (
                  <StatusBadge value="missing" label={policy ? "等待首次探测" : "尚未保存巡检"} />
                )}
                {gapBadge && <StatusBadge value={gapBadge.value} label={gapBadge.label} />}
              </div>

              {canManage && (
                <div className="ch-btn-group">
                  {settings && (
                    <ActionButton
                      size="sm"
                      disabled={!hub.writable || anyBusy}
                      disabledReason={hub.whyCannot()}
                      onClick={() => { void onTrialProbe(probe_key, settings); }}
                    >
                      {busyKind === "trial" ? "试跑中…" : "试跑一次"}
                    </ActionButton>
                  )}
                  <ActionButton
                    size="sm"
                    disabled={anyBusy}
                    onClick={() => onSetEditingKey(isEditing ? null : probe_key)}
                  >
                    {isEditing ? "收起配置" : policy ? "编辑配置" : "保存并启用"}
                  </ActionButton>
                  {policy && (
                    <ActionButton
                      size="sm"
                      disabled={!hub.writable || anyBusy}
                      disabledReason={hub.whyCannot()}
                      onClick={() => { void onToggleEnabled(entry); }}
                    >
                      {busyKind === "toggle" ? "处理中…" : policy.settings.enabled ? "停用" : "启用"}
                    </ActionButton>
                  )}
                  <ActionButton
                    size="sm"
                    variant="danger"
                    disabled={!hub.writable || anyBusy}
                    disabledReason={hub.whyCannot()}
                    onClick={() => {
                      setDeleteError(null);
                      setDeletingKey(probe_key);
                    }}
                  >
                    <IconTrash size={12} />
                    <span>删除</span>
                  </ActionButton>
                </div>
              )}
            </div>

            {policy ? (
              <div className="ch-stack-xs">
                <strong>策略 r{policy.revision} · {settingsText(policy.settings)}</strong>
                <p className="ch-muted">
                  每 {formatDuration(policy.settings.interval_seconds)}一次 · 超时 {formatDuration(policy.settings.timeout_seconds)} ·
                  连续失败 {policy.settings.failure_threshold} 次告警 · 恢复观察 {formatDuration(policy.settings.recovery_seconds)}
                </p>
              </div>
            ) : (
              <Callout tone="warn" title="当前探针仅有试跑记录，尚未正式保存">
                试跑仅用于验证配置，当前探针尚未保存，点击「保存并启用」展开表单并提交后才会开始定期监测。
              </Callout>
            )}

            {(latest || entry.next_scheduled_at || entry.last_success_at) && (
              <KeyValueGrid items={[
                ...(latest ? [{ label: `最近探测 #${latest.sequence}`, value: resultText(latest.result) }] : []),
                { label: "最后观测时间", value: <TimeText value={latest?.observed_at} fallback="暂无样本" /> },
                {
                  label: "下次计划采样时间",
                  value: (
                    <TimeText
                      value={entry.next_scheduled_at}
                      fallback={policy?.settings.enabled ? "等待调度" : "未调度"}
                    />
                  ),
                },
                ...(latest?.scheduled_at ? [{ label: "最近计划采样时间", value: <TimeText value={latest.scheduled_at} /> }] : []),
                ...(latest ? [{ label: "Hub 收到时间", value: <TimeText value={latest.received_at} /> }] : []),
                { label: "最后成功时间", value: <TimeText value={entry.last_success_at} fallback="暂无数据" /> },
              ]} />
            )}

            {hasGapOrSamplerIssue && (
              <Callout tone={gapTone} title={gapTitle}>
                {gapReason === "node_unreachable" && (
                  <div>目标节点未在计划窗口内响应，请检查节点连接状态；这与业务接口探测失败不同。</div>
                )}
                {(gapReason === "sampler_error" || Boolean(samplerError)) && (
                  <div>采样器未能完成本次探测，请核对探针地址、网络或执行器日志；这不代表业务接口本身返回错误。</div>
                )}
                <div className="ch-row ch-row-wrap ch-field-hint">
                  {gapReason && <span>漏采原因：{PROBE_GAP_REASON_LABELS[gapReason] ?? gapReason}</span>}
                  {consecutiveGaps > 0 && <span>连续漏采：{consecutiveGaps} 次</span>}
                  {entry.last_gap_at && <span>最近漏采：<TimeText value={entry.last_gap_at} /></span>}
                  {latest?.gap_before && <span>最近样本前存在采样间隔</span>}
                </div>
                {samplerError && <div className="ch-mono ch-field-hint ch-mt-xs">采样器报错：{samplerError}</div>}
              </Callout>
            )}

            {trial && !isEditing && (
              <div className="ch-card-subtle">
                <div className="ch-row ch-row-wrap">
                  <strong>上次试跑</strong>
                  <TimeText value={trial.created_at} />
                  {!policy && <StatusBadge value="warn" label="未保存" />}
                </div>
                <p className="ch-muted">
                  {settingsText(trial.settings)} · 超时 {formatDuration(trial.settings.timeout_seconds)}
                </p>
                <div>
                  {trial.result
                    ? trialResultHeadline(trial.result)
                    : trial.expired
                      ? "试跑已超时，请重试"
                      : "试跑已发起，等待节点回报结果…"}
                </div>
              </div>
            )}

            {cardError && (
              <Callout tone="danger" title={`探针操作失败：${cardError.title}`}>
                {cardError.hint ?? "请稍后重试。"}
              </Callout>
            )}

            {canManage && isEditing && (
              <div className="ch-card-subtle">
                <ProbeEditorForm
                  key={`${probe_key}:${policy?.revision ?? "unsaved"}`}
                  hub={hub}
                  initial={settings}
                  lockKey
                  hasSavedPolicy={Boolean(policy)}
                  serviceOptions={serviceOptions}
                  busyKind={busyKind}
                  trialFeedback={slotTrial}
                  onSave={async payload => {
                    const res = await onSaveProbe(probe_key, payload);
                    if (res.ok) onSetEditingKey(null);
                    return res;
                  }}
                  onTrial={payload => onTrialProbe(probe_key, payload)}
                  onRefreshTrial={onRefresh}
                  onCancel={() => onSetEditingKey(null)}
                />
              </div>
            )}
          </div>
        );
      })}

      <ConfirmDialog
        open={Boolean(deletingKey)}
        title={`删除探针「${deletingKey ?? ""}」？`}
        confirmLabel="确认删除"
        busy={deletingBusy}
        description={
          <div className="ch-form-stack">
            <p className="ch-muted">删除后将停止该探针的定期健康检查，历史探测记录仍保留供排查。</p>
            {resolvedDeleteError && (
              <Callout tone="danger" title={`删除探针失败：${resolvedDeleteError.title}`}>
                {resolvedDeleteError.hint ?? "请稍后重试。"}
              </Callout>
            )}
          </div>
        }
        onCancel={() => {
          if (!deletingBusy) {
            setDeletingKey(null);
            setDeleteError(null);
          }
        }}
        onConfirm={() => { void handleConfirmDelete(); }}
      />
    </div>
  );
}
