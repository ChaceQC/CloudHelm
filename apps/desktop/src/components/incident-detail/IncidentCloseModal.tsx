import { useEffect, useState, type ReactNode } from "react";
import type { IncidentDetailView } from "../../types";
import { ModalShell } from "../ModalShell";
import { ActionButton, Callout, ErrorNotice, KeyValueGrid, StatusBadge, TimeText } from "../Primitives";

export function IncidentCloseModal({
  open,
  data,
  closing,
  error,
  pendingButton,
  onConfirm,
  onClose,
}: {
  open: boolean;
  data: IncidentDetailView;
  closing: boolean;
  error: string;
  pendingButton?: ReactNode;
  onConfirm: (note: string) => void;
  onClose: () => void;
}) {
  const [note, setNote] = useState("");
  const { incident, recovery } = data;
  const hasBusinessProbes = data.has_business_probes ?? incident.has_business_probes ?? true;
  const blockedByRecovery = incident.status !== "resolved" || recovery.length > 0;

  useEffect(() => {
    if (open) setNote("");
  }, [open, incident.incident_id]);

  return (
    <ModalShell
      open={open}
      size="md"
      busy={closing}
      dirty={note.trim() !== ""}
      onClose={onClose}
      bodyClassName="ch-form-stack"
      title={`确认关闭「${incident.environment_id}」故障？`}
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" disabled={closing} onClick={requestClose}>
            取消
          </button>
          <ActionButton
            type="button"
            variant="primary"
            disabled={closing || blockedByRecovery}
            disabledReason={blockedByRecovery ? "当前尚未满足持续恢复条件，暂不能关闭故障" : undefined}
            onClick={() => onConfirm(note.trim())}
          >
            {closing ? "关闭中…" : "确认关闭故障"}
          </ActionButton>
        </>
      )}
    >
      <KeyValueGrid items={[
        { label: "故障影响", value: incident.impact },
        { label: "当前状态", value: <StatusBadge value={incident.status} domain="incident" /> },
        { label: "业务恢复时间", value: <TimeText value={incident.resolved_at} fallback="尚未确认恢复" /> },
        { label: "持续恢复检查", value: blockedByRecovery ? `尚有 ${recovery.length} 项待满足` : "已满足持续恢复条件" },
      ]} />

      {blockedByRecovery ? (
        <Callout tone="warn" title="尚未满足关闭条件">
          {recovery.length > 0 ? (
            <div className="ch-stack-xs">
              {recovery.map(line => <div key={line}>• {line}</div>)}
            </div>
          ) : (
            <span>只有已恢复的故障才能关闭。</span>
          )}
        </Callout>
      ) : (
        <Callout tone="success" title="恢复观察结论">
          <div>
            {data.recovery_note
              || (hasBusinessProbes
                ? "健康探测已连续通过恢复观察窗口，业务运行正常，可安全关闭本次故障。"
                : "当前环境未配置业务探针，请确认服务已恢复正常后再关闭本次故障。")}
          </div>
          <div className="ch-field-hint ch-mt-xs">
            关闭后将停止本次故障的后续处置与提醒；若后续再次出现异常，系统会关联本次记录新建复发故障。
          </div>
        </Callout>
      )}

      <label className="ch-field">
        <span className="ch-field-label">关闭说明 / 复盘备注（可选）</span>
        <textarea
          className="ch-textarea"
          rows={3}
          maxLength={512}
          disabled={closing}
          value={note}
          onChange={e => setNote(e.target.value)}
          placeholder="例如 已定位根因并验证核心接口恢复正常，可留作复盘备注"
        />
      </label>

      {error && (
        <ErrorNotice code={error} prefix="关闭故障失败" action={pendingButton} />
      )}
    </ModalShell>
  );
}
