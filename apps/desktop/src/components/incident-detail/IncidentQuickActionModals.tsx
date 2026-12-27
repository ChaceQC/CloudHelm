import type { ReactNode } from "react";
import type { IncidentLiveSourceView, IncidentView } from "../../types";
import { IconAlert } from "../Icons";
import { ModalShell } from "../ModalShell";
import { Callout, ErrorNotice } from "../Primitives";

export function IncidentRestartModal({
  open,
  incident,
  restartServices,
  selectedServices,
  canQuickApproveRestart,
  restarting,
  dirty,
  error,
  pendingButton,
  onToggleService,
  onSubmit,
  onClose,
}: {
  open: boolean;
  incident: IncidentView;
  restartServices: string[];
  selectedServices: string[];
  canQuickApproveRestart: boolean;
  restarting: boolean;
  dirty: boolean;
  error: string;
  pendingButton?: ReactNode;
  onToggleService: (name: string) => void;
  onSubmit: () => void;
  onClose: () => void;
}) {
  return (
    <ModalShell
      open={open}
      size="sm"
      busy={restarting}
      dirty={dirty}
      onClose={onClose}
      bodyClassName="ch-form-stack"
      title={
        <>
          <IconAlert size={16} />
          <span>
            {canQuickApproveRestart
              ? `确认批准重启「${incident.environment_id}」服务？`
              : `提交「${incident.environment_id}」重启申请？`}
          </span>
        </>
      }
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" disabled={restarting} onClick={requestClose}>
            取消
          </button>
          <button
            type="button"
            className={`ch-btn ${canQuickApproveRestart ? "ch-btn-danger" : "ch-btn-primary"}`}
            disabled={restarting || selectedServices.length === 0}
            onClick={onSubmit}
          >
            {restarting
              ? "提交中…"
              : canQuickApproveRestart
                ? `确认重启（${selectedServices.length} 个服务）`
                : `提交申请（${selectedServices.length} 个服务）`}
          </button>
        </>
      )}
    >
      <p className="ch-muted">
        {canQuickApproveRestart
          ? "选择需要按原镜像重启的常驻服务，重启期间对应服务会短暂中断。"
          : "选择需要按原镜像重启的常驻服务；提交后需由具备环境维护审批权限的成员批准执行。"}
      </p>
      <Callout tone="info">
        重启服务成功后不会自动关闭故障，系统会继续等待健康探测连续通过恢复窗口后再确认业务恢复。
      </Callout>
      <div className="ch-stack-xs">
        {restartServices.map(name => (
          <label key={name} className="ch-check">
            <input
              type="checkbox"
              checked={selectedServices.includes(name)}
              disabled={restarting}
              onChange={() => onToggleService(name)}
            />
            <span className="ch-mono">{name}</span>
            {incident.affected_services?.includes(name) && <span className="ch-code-tag">受影响</span>}
          </label>
        ))}
      </div>
      {selectedServices.length === 0 && (
        <span className="ch-field-hint">请至少选择一个要重启的服务。</span>
      )}
      {error && (
        <ErrorNotice
          code={error}
          prefix={canQuickApproveRestart ? "批准重启失败" : "申请重启失败"}
          action={pendingButton}
        />
      )}
    </ModalShell>
  );
}

export function IncidentRepairModal({
  open,
  incident,
  existingRepairCount,
  isMixedRuntime,
  currentRuntime,
  repairTargetServices,
  criteria,
  startingRepair,
  dirty,
  error,
  pendingButton,
  onToggleService,
  onCriteriaChange,
  onSubmit,
  onClose,
}: {
  open: boolean;
  incident: IncidentView;
  existingRepairCount: number;
  isMixedRuntime: boolean;
  currentRuntime: IncidentLiveSourceView | null;
  repairTargetServices: string[];
  criteria: string;
  startingRepair: boolean;
  dirty: boolean;
  error: string;
  pendingButton?: ReactNode;
  onToggleService: (name: string) => void;
  onCriteriaChange: (value: string) => void;
  onSubmit: () => void;
  onClose: () => void;
}) {
  return (
    <ModalShell
      open={open}
      size="md"
      busy={startingRepair}
      dirty={dirty}
      onClose={onClose}
      bodyClassName="ch-form-stack"
      title={existingRepairCount > 0
        ? `为「${incident.environment_id}」发起补充修复？`
        : `基于线上版本为「${incident.environment_id}」发起修复？`}
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" disabled={startingRepair} onClick={requestClose}>
            取消
          </button>
          <button
            type="button"
            className="ch-btn ch-btn-primary"
            disabled={startingRepair || (isMixedRuntime && repairTargetServices.length === 0)}
            onClick={onSubmit}
          >
            {startingRepair ? "提交中…" : existingRepairCount > 0 ? "发起补充修复" : "发起修复"}
          </button>
        </>
      )}
    >
      <p className="ch-muted">将基于当前线上版本创建新的修复任务并开始处理。</p>
      {isMixedRuntime && currentRuntime && (
        <div className="ch-field">
          <Callout tone="warn" title="当前环境为混合版本，请先选择同一发布版本的目标服务">
            选定的服务需归属同一发布版本，提交后将按对应版本的源码提交创建维护分支。
          </Callout>
          <div className="ch-stack-xs ch-mt-xs">
            {(currentRuntime.services ?? []).map(svc => (
              <label key={svc.service} className="ch-check">
                <input
                  type="checkbox"
                  checked={repairTargetServices.includes(svc.service)}
                  disabled={startingRepair}
                  onChange={() => onToggleService(svc.service)}
                />
                <span className="ch-mono">{svc.service}</span>
                {incident.affected_services?.includes(svc.service) && <span className="ch-code-tag">受影响</span>}
                {svc.origin_release_id && <span className="ch-field-hint ch-mono">版本 {svc.origin_release_id}</span>}
              </label>
            ))}
          </div>
          {repairTargetServices.length === 0 && (
            <span className="ch-field-hint">请至少勾选一个目标服务。</span>
          )}
        </div>
      )}
      <label className="ch-field">
        <span className="ch-field-label">补充验收要求（可选）</span>
        <textarea
          className="ch-textarea"
          rows={3}
          maxLength={2048}
          disabled={startingRepair}
          placeholder="留空则按故障现场和诊断结果自动生成"
          value={criteria}
          onChange={e => onCriteriaChange(e.target.value)}
        />
      </label>
      {error && (
        <ErrorNotice code={error} prefix="发起修复失败" action={pendingButton} />
      )}
    </ModalShell>
  );
}
