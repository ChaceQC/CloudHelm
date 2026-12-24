import { useEffect, useState } from "react";
import { taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { TASK_ATTENTION_LABELS } from "../lib/status";
import type { InboxHumanTest, InboxIncidentAction, InboxTaskAttention } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconAlert, IconArrowUpRight, IconClose, IconPlay, IconShieldAlert } from "./Icons";
import { ActionButton, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

export { ApprovalInboxCard, ConfigNeededInboxCard } from "./InboxDeliveryCards";
export { MissingConfigForm } from "./MissingConfigForm";

const SUGGESTED_LABELS: Record<InboxIncidentAction["suggested_action"], string> = {
  request_restart: "建议重启服务",
  request_repair: "建议发起修复",
  close: "已恢复，待关闭",
  inspect: "建议排查详情",
};

export function IncidentInboxCard({
  hub,
  projectId,
  item,
  nav,
}: {
  hub: Hub;
  projectId: string;
  item: InboxIncidentAction;
  nav: AppNavigation;
}) {
  const availableServices = item.services?.length ? item.services : (item.affected_services ?? []);
  const [restartOpen, setRestartOpen] = useState(false);
  const [selectedServices, setSelectedServices] = useState<string[]>([]);
  const [repairOpen, setRepairOpen] = useState(false);
  const [criteria, setCriteria] = useState("");
  const [busyAction, setBusyAction] = useState<"restart" | "repair" | null>(null);
  const [error, setError] = useState("");

  const baseRoute = `/api/projects/${encodeURIComponent(projectId)}/incidents/${encodeURIComponent(item.incident_id)}`;

  useEffect(() => {
    if (!restartOpen) return;
    const affected = (item.affected_services ?? []).filter(s => availableServices.includes(s));
    setSelectedServices(affected.length > 0 ? affected : availableServices.slice(0, 1));
  }, [restartOpen, item.incident_id]);

  const toggleService = (name: string) => {
    setSelectedServices(prev => prev.includes(name) ? prev.filter(s => s !== name) : [...prev, name]);
  };

  const runQuickRestart = async () => {
    if (availableServices.length > 0 && selectedServices.length === 0) return;
    setError("");
    setBusyAction("restart");
    const body: Record<string, unknown> = selectedServices.length > 0 ? { services: selectedServices } : {};
    const outcome = await hub.command(`${baseRoute}/restarts/quick-approve`, body);
    setBusyAction(null);
    setRestartOpen(false);
    if (outcome.ok) void hub.refreshInbox();
    else if (outcome.error) setError(outcome.error);
  };

  const runQuickRepair = async () => {
    setError("");
    setBusyAction("repair");
    const body: Record<string, unknown> = {};
    if (criteria.trim()) body.acceptance_criteria = criteria.trim();
    const outcome = await hub.command(`${baseRoute}/repair/quick-start`, body);
    setBusyAction(null);
    setRepairOpen(false);
    if (outcome.ok) {
      setCriteria("");
      void hub.refreshInbox();
      const taskId = outcome.receipt?.result?.task_id;
      if (typeof taskId === "string" && taskId) nav.openTask(taskId);
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  const restartDisabledReason = item.status === "observing"
    ? "服务已恢复并进入观察期，当前无需重启服务"
    : !item.release_id
      ? "故障未关联到已部署版本，请先查看故障详情排查"
      : !item.can_quick_restart
        ? "需要故障响应与部署审批权限"
        : hub.whyCannot();

  const repairDisabledReason = !item.release_id
    ? "故障未关联到线上版本，无法定位代码提交"
    : !item.can_quick_repair
      ? "需要故障响应、故障申请、任务控制、项目管理与验收归档权限"
      : hub.whyCannot();

  return (
    <article className={`ch-inbox-card ${item.severity === "critical" ? "accent-danger" : "accent-warn"}`}>
      <div className="ch-inbox-card-head">
        <div className="ch-inbox-card-title-group">
          <span className={`ch-inbox-kind-pill ${item.severity === "critical" ? "danger" : "warn"}`}>
            <IconShieldAlert size={12} />
            {item.severity === "critical" ? "严重故障" : "线上告警"}
          </span>
          <h3 className="ch-inbox-card-title">{item.impact}</h3>
          <StatusBadge
            value={item.status === "resolved" ? "passed" : "warn"}
            label={item.status === "observing" ? "服务已恢复，观察中" : SUGGESTED_LABELS[item.suggested_action]}
          />
        </div>
        <div className="ch-btn-group">
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openIncident(item.incident_id)}>
            <span>查看故障详情</span>
            <IconArrowUpRight size={12} />
          </button>
          {item.status !== "resolved" && (
            <>
              <ActionButton
                size="sm"
                variant={item.suggested_action === "request_restart" ? "danger" : "default"}
                disabled={!!restartDisabledReason || busyAction !== null}
                disabledReason={restartDisabledReason}
                onClick={() => setRestartOpen(true)}
              >
                {busyAction === "restart" ? "处理中…" : "批准重启服务"}
              </ActionButton>
              <ActionButton
                size="sm"
                variant={item.suggested_action === "request_repair" ? "primary" : "default"}
                disabled={!!repairDisabledReason || busyAction !== null}
                disabledReason={repairDisabledReason}
                onClick={() => setRepairOpen(true)}
              >
                {busyAction === "repair" ? "启动中…" : "发起自动修复"}
              </ActionButton>
            </>
          )}
        </div>
      </div>

      <div className="ch-inbox-meta-row">
        <span>环境 <strong>{item.environment_id}</strong></span>
        {item.affected_services && item.affected_services.length > 0 && (
          <span>受影响服务 <strong className="ch-mono">{item.affected_services.join("、")}</strong></span>
        )}
        <span>发现于 <TimeText value={item.opened_at} /></span>
        {item.release_id && <IdChip value={item.release_id} label="线上版本" onClick={() => nav.openObject(item.release_id!)} />}
        {item.investigation_state && (
          <StatusBadge
            value={item.investigation_state}
            label={item.investigation_state === "succeeded" ? "运维 Agent 调查完成" : item.investigation_state === "running" || item.investigation_state === "queued" ? "运维 Agent 调查中" : "调查已结束"}
          />
        )}
      </div>

      <p className="ch-inbox-summary"><strong>诊断结论：</strong>{item.diagnosis_summary}</p>
      {item.agent_summary && (
        <div className="ch-card-subtle" style={{ whiteSpace: "pre-wrap", fontSize: 12 }}>
          <strong>运维 Agent 调查建议：</strong>{"\n"}{item.agent_summary}
        </div>
      )}

      {error && <ErrorNotice code={error} prefix="故障处置失败" />}

      {restartOpen && (
        <div
          className="ch-backdrop"
          role="dialog"
          aria-modal="true"
          aria-label="批准重启服务"
          onClick={e => { if (e.target === e.currentTarget && !busyAction) setRestartOpen(false); }}
        >
          <div className="ch-modal ch-modal-sm">
            <div className="ch-modal-head">
              <h2 className="ch-modal-title" style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
                <span>确认批准重启「{item.environment_id}」服务？</span>
              </h2>
              <button
                type="button"
                className="ch-btn ch-btn-ghost ch-btn-icon"
                disabled={busyAction === "restart"}
                aria-label="关闭"
                onClick={() => setRestartOpen(false)}
              >
                <IconClose size={15} />
              </button>
            </div>
            <div className="ch-modal-body ch-form-stack">
              <p style={{ margin: 0 }}>将按原镜像重启所选服务，期间对应服务会短暂中断。</p>
              {availableServices.length > 0 && (
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  {availableServices.map(name => (
                    <label key={name} className="ch-check" style={{ fontSize: 13 }}>
                      <input
                        type="checkbox"
                        checked={selectedServices.includes(name)}
                        disabled={busyAction === "restart"}
                        onChange={() => toggleService(name)}
                      />
                      <span className="ch-mono">{name}</span>
                      {item.affected_services?.includes(name) && <span className="ch-code-tag">受影响</span>}
                    </label>
                  ))}
                  {selectedServices.length === 0 && (
                    <span className="ch-muted" style={{ fontSize: 12 }}>请至少选择一个要重启的服务。</span>
                  )}
                </div>
              )}
            </div>
            <div className="ch-modal-foot">
              <button type="button" className="ch-btn" disabled={busyAction === "restart"} onClick={() => setRestartOpen(false)}>
                取消
              </button>
              <button
                type="button"
                className="ch-btn ch-btn-danger"
                disabled={busyAction === "restart" || (availableServices.length > 0 && selectedServices.length === 0)}
                onClick={() => { void runQuickRestart(); }}
              >
                {busyAction === "restart" ? "提交中…" : "确认批准重启"}
              </button>
            </div>
          </div>
        </div>
      )}

      <ConfirmDialog
        open={repairOpen}
        title={`基于线上版本为「${item.environment_id}」发起自动修复？`}
        confirmLabel="确认发起自动修复"
        danger={false}
        busy={busyAction === "repair"}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>将基于当前线上版本创建修复任务并开始处理。</p>
            <label className="ch-field">
              <span className="ch-field-label">补充验收要求（可选）</span>
              <textarea
                className="ch-textarea"
                rows={3}
                maxLength={2048}
                placeholder="留空则按故障现场与诊断结论自动生成验收说明"
                value={criteria}
                onChange={e => setCriteria(e.target.value)}
              />
            </label>
          </div>
        }
        onCancel={() => { if (!busyAction) setRepairOpen(false); }}
        onConfirm={() => { void runQuickRepair(); }}
      />
    </article>
  );
}

export function AttentionInboxCard({
  hub,
  item,
  nav,
}: {
  hub: Hub;
  item: InboxTaskAttention;
  nav: AppNavigation;
}) {
  const [resuming, setResuming] = useState(false);
  const [error, setError] = useState("");
  const task = hub.tasks.find(t => t.task_id === item.task_id);
  const { attention } = item;

  const resumeTask = async () => {
    if (!task) return;
    setError("");
    setResuming(true);
    const outcome = await hub.command(`${taskPath(task.task_id)}/resume`, {
      expected_version: task.version,
      expected_control_revision: task.control_revision,
      expected_input_validity_revision: task.input_validity_revision,
    });
    setResuming(false);
    if (outcome.ok) void hub.refreshInbox();
    else if (outcome.error) setError(outcome.error);
  };

  const openAction = () => {
    if (attention.kind === "human_decision" || attention.kind === "human_handoff") {
      nav.openTask(item.task_id, "agent");
    } else if (attention.kind === "human_test") {
      nav.openTask(item.task_id, "human_test");
    } else {
      nav.openTask(item.task_id);
    }
  };

  const actionLabel =
    attention.kind === "human_decision" ? "查看选项并回复"
      : attention.kind === "human_handoff" ? "查看工作区交接"
        : attention.kind === "operation_unknown" ? "核对操作结果"
          : attention.kind === "merge_conflict" ? "查看冲突并处理"
            : "前往处理";

  const resumeDisabledReason = hub.whyCannot("task.command")
    ?? (task && task.state === "paused" && task.input_status !== "valid"
      ? "请先在工作区确认人工交还的输入，再恢复任务" : undefined);

  return (
    <article className={`ch-inbox-card ${attention.kind === "failed" ? "accent-danger" : "accent-warn"}`}>
      <div className="ch-inbox-card-head">
        <div className="ch-inbox-card-title-group">
          <span className={`ch-inbox-kind-pill ${attention.kind === "failed" ? "danger" : "warn"}`}>
            <IconAlert size={12} />
            {TASK_ATTENTION_LABELS[attention.kind] ?? "需要处理"}
          </span>
          <h3 className="ch-inbox-card-title">{item.title}</h3>
          <span className="ch-code-tag">{item.collaboration_mode === "multi" ? "多 Agent" : "单开发"}</span>
        </div>
        <div className="ch-btn-group">
          {attention.kind === "paused" && task && (
            <ActionButton
              size="sm"
              variant="primary"
              disabled={!!resumeDisabledReason || resuming}
              disabledReason={resumeDisabledReason}
              onClick={() => { void resumeTask(); }}
            >
              <IconPlay size={11} />
              <span>{resuming ? "恢复中…" : "恢复任务"}</span>
            </ActionButton>
          )}
          <button type="button" className="ch-btn ch-btn-sm" onClick={openAction}>
            <span>{actionLabel}</span>
            <IconArrowUpRight size={12} />
          </button>
        </div>
      </div>

      <p className="ch-inbox-summary">{attention.summary}</p>
      <div className="ch-inbox-meta-row">
        <span>建议下一步：{attention.next_action}</span>
        <span className="ch-mono">{shortenId(item.task_id, 10, 4)}</span>
      </div>
      {error && <ErrorNotice code={error} prefix="恢复任务失败" />}
    </article>
  );
}

export function HumanTestInboxCard({
  item,
  nav,
}: {
  item: InboxHumanTest;
  nav: AppNavigation;
}) {
  return (
    <article className="ch-inbox-card accent-info">
      <div className="ch-inbox-card-head">
        <div className="ch-inbox-card-title-group">
          <span className="ch-inbox-kind-pill info">待人工测试</span>
          <h3 className="ch-inbox-card-title">{item.title}</h3>
          {item.session_state && <StatusBadge value={item.session_state} />}
        </div>
        <button
          type="button"
          className="ch-btn ch-btn-sm ch-btn-primary"
          onClick={() => nav.openTask(item.task_id, "human_test")}
        >
          <span>进入人工测试</span>
          <IconArrowUpRight size={12} />
        </button>
      </div>
      <p className="ch-inbox-summary">{item.summary}</p>
      <div className="ch-inbox-meta-row">
        <span>下一步：{item.next_action}</span>
        {!item.can_conclude && <span className="ch-muted">当前账号无提交测试结论的权限</span>}
      </div>
    </article>
  );
}
