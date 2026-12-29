import { useEffect, useState } from "react";
import { objectPath, taskPath } from "../api";
import type { AppNavigation } from "../lib/navigation";
import { formatTaskAttentionLabel, statusInfo } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import { useUxMode } from "../lib/uxMode";
import type { EnvironmentView, InboxHumanTest, InboxIncidentAction, InboxTaskAttention } from "../types";
import type { Hub } from "../useHub";
import { IconAlert, IconArrowUpRight, IconChevronDown, IconPlay } from "./Icons";
import { MarkdownView } from "./MarkdownView";
import { ModalShell } from "./ModalShell";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

export { ApprovalInboxCard, ConfigNeededInboxCard } from "./InboxDeliveryCards";
export { MissingConfigForm } from "./MissingConfigForm";

const SUGGESTED_LABELS: Record<InboxIncidentAction["suggested_action"], string> = {
  request_restart: "建议重启",
  request_rollback: "建议回滚",
  request_repair: "建议修复",
  close: "已恢复待关",
  inspect: "建议排查",
};

export function IncidentInboxCard({
  hub, projectId, item, nav,
}: {
  hub: Hub;
  projectId: string;
  item: InboxIncidentAction;
  nav: AppNavigation;
}) {
  const { isExpert } = useUxMode();
  const availableServices = item.services?.length ? item.services : (item.affected_services ?? []);
  const [restartOpen, setRestartOpen] = useState(false);
  const [selectedServices, setSelectedServices] = useState<string[]>([]);
  const [repairOpen, setRepairOpen] = useState(false);
  const [criteria, setCriteria] = useState("");
  const restartAction = useCommandAction(hub);
  const repairAction = useCommandAction(hub);

  const workerOffline = hub.stackHealth?.worker.online === false;
  const baseRoute = `/api/projects/${encodeURIComponent(projectId)}/incidents/${encodeURIComponent(item.incident_id)}`;
  const envRoute = objectPath(projectId, "environments", item.binding_id);
  const envDetailQuery = useScopedQuery<EnvironmentView>({
    hub,
    route: envRoute,
    enabled: restartOpen,
    deps: [hub.domainRevs.environmentById[item.binding_id], hub.domainRevs.environments],
  });
  const envRef = hub.environments.find(o => o.binding_id === item.binding_id);
  const environmentRevision = envDetailQuery.data?.environment_revision ?? envRef?.revision ?? 0;
  const restartLock = `incident:${item.incident_id}:restart`;
  const repairLock = `incident:${item.incident_id}:repair`;
  const restarting = restartAction.isRunning("restart");
  const repairing = repairAction.isRunning("repair");

  const renderPendingRetry = (action: ReturnType<typeof useCommandAction>) => {
    const pending = action.pendingConflict
      ? hub.pending.find(p => p.idempotency_key === action.pendingConflict!.idempotency_key) ?? null
      : null;
    if (!pending) return undefined;
    const retryBusy = hub.isBusy(`retry:${pending.idempotency_key}`);
    return (
      <button
        type="button"
        className="ch-btn ch-btn-sm"
        disabled={retryBusy}
        onClick={() => {
          void hub.retry(pending).then(outcome => {
            if (outcome.ok) action.clearError();
            else if (outcome.error) action.setError(outcome.error);
          });
        }}
      >
        {retryBusy ? "核对中…" : "核对结果"}
      </button>
    );
  };

  const defaultSelectedServices = (() => {
    const affected = (item.affected_services ?? []).filter(s => availableServices.includes(s));
    return affected.length > 0 ? affected : availableServices.slice(0, 1);
  })();

  useEffect(() => {
    if (!restartOpen) return;
    setSelectedServices(defaultSelectedServices);
  }, [restartOpen, item.incident_id]);

  const restartDirty = restartOpen && (
    selectedServices.length !== defaultSelectedServices.length
    || selectedServices.some(s => !defaultSelectedServices.includes(s))
  );
  const repairDirty = repairOpen && criteria.trim() !== "";

  const toggleService = (name: string) => {
    setSelectedServices(prev => prev.includes(name) ? prev.filter(s => s !== name) : [...prev, name]);
  };

  const runQuickRestart = async () => {
    if (restarting || (availableServices.length > 0 && selectedServices.length === 0)) return;
    const body: Record<string, unknown> = {
      expected_environment_revision: environmentRevision,
      services: selectedServices.length > 0 ? selectedServices : availableServices,
      incident_id: item.incident_id,
    };
    const outcome = await restartAction.run(`${envRoute}/restarts/quick-approve`, body, "POST", {
      actionKey: "restart", lockKey: restartLock,
    });
    if (outcome.ok) {
      setRestartOpen(false);
      void hub.refreshInbox();
    }
  };

  const runQuickRepair = async () => {
    if (repairing) return;
    const body: Record<string, unknown> = {};
    if (criteria.trim()) body.acceptance_criteria = criteria.trim();
    const outcome = await repairAction.run(`${baseRoute}/repair/quick-start`, body, "POST", {
      actionKey: "repair", lockKey: repairLock,
    });
    if (outcome.ok) {
      setRepairOpen(false);
      setCriteria("");
      void hub.refreshInbox();
      const taskId = outcome.receipt?.result?.task_id;
      if (typeof taskId === "string" && taskId) nav.openTask(taskId);
    }
  };

  const restartDisabledReason = item.status === "observing"
    ? "服务已恢复并进入观察期，当前无需重启服务"
    : !item.can_quick_restart
      ? "需要环境维护审批权限"
      : hub.whyCannot("maintenance.approve", restartLock);

  const repairDisabledReason = !item.release_id
    ? "故障未关联到线上版本，无法定位代码提交"
    : !item.can_quick_repair
      ? "需要故障响应、任务控制与项目管理权限"
      : hub.whyCannot(undefined, repairLock);

  const primaryActionKind: "restart" | "rollback" | "repair" | null = (() => {
    if (item.status === "resolved") return null;
    if (item.suggested_action === "request_restart") return "restart";
    if (item.suggested_action === "request_rollback") return "rollback";
    if (item.suggested_action === "request_repair") return "repair";
    if (item.suggested_action === "close") return null;
    if (item.release_id && item.can_quick_repair) return "repair";
    if (item.release_id && item.can_quick_restart && item.status !== "observing") return "restart";
    return null;
  })();

  const secondaryActionKind: "restart" | "repair" | null = item.status === "resolved"
    ? null
    : primaryActionKind === "restart" || primaryActionKind === "rollback"
      ? "repair"
      : primaryActionKind === "repair" && item.status !== "observing"
        ? "restart"
        : null;

  const tone = item.severity === "critical" ? "danger" : "warn";

  return (
    <article className="ch-inbox-row">
      <div className="ch-inbox-row-main">
        <div className="ch-inbox-row-body">
          <div className="ch-inbox-row-top">
            <span className={`ch-inbox-dot ${tone}`} aria-hidden="true" />
            <span className={`ch-inbox-kind-pill ${tone}`}>
              {item.severity === "critical" ? "严重故障" : "线上告警"}
            </span>
            <h3 className="ch-inbox-row-title">{item.impact}</h3>
            <StatusBadge
              value={item.status}
              domain="incident"
              label={item.status === "observing" ? "恢复观察中" : SUGGESTED_LABELS[item.suggested_action]}
            />
          </div>

          <div className="ch-inbox-row-sub">
            <span className="ch-inbox-sub-strong">{item.environment_id}</span>
            {item.affected_services && item.affected_services.length > 0 && (
              <span className="ch-mono">{item.affected_services.join("、")}</span>
            )}
            {item.diagnosis_summary && (
              <span className="ch-inbox-sub-desc" title={item.diagnosis_summary}>{item.diagnosis_summary}</span>
            )}
            <TimeText value={item.opened_at} />
            {item.investigation_state && (
              <span>调查 {statusInfo(item.investigation_state, "run").label}</span>
            )}
          </div>
        </div>

        <div className="ch-inbox-row-actions">
          <button type="button" className="ch-btn ch-btn-sm ch-btn-ghost" onClick={() => nav.openIncident(item.incident_id)}>
            详情
          </button>
          {primaryActionKind === "restart" && (
            <ActionButton size="sm" variant="danger" disabled={!!restartDisabledReason || restarting} disabledReason={restartDisabledReason} onClick={() => { restartAction.clearError(); setRestartOpen(true); }}>
              {restarting ? "处理中…" : "批准重启"}
            </ActionButton>
          )}
          {primaryActionKind === "rollback" && (
            <ActionButton size="sm" variant="primary" onClick={() => nav.openDeploy(item.binding_id, "environments")}>
              前往回滚
            </ActionButton>
          )}
          {primaryActionKind === "repair" && (
            <ActionButton size="sm" variant="primary" disabled={!!repairDisabledReason || repairing} disabledReason={repairDisabledReason} onClick={() => { repairAction.clearError(); setRepairOpen(true); }}>
              {repairing ? "启动中…" : "发起修复"}
            </ActionButton>
          )}
          {primaryActionKind === null && (
            <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => nav.openIncident(item.incident_id)}>
              <span>查看故障</span>
              <IconArrowUpRight size={12} />
            </button>
          )}
        </div>
      </div>

      {isExpert && (item.release_id || item.delivery_id) && (
        <div className="ch-inbox-row-extra">
          {item.release_id && <IdChip value={item.release_id} label="版本 ID" onClick={() => nav.openRelease(item.release_id!)} />}
          {item.delivery_id && <IdChip value={item.delivery_id} label="交付 ID" onClick={() => nav.openDelivery(item.delivery_id!)} />}
        </div>
      )}

      {(item.agent_summary || secondaryActionKind) && (
        <details className="ch-disclosure ch-inbox-disclosure">
          <summary>
            <span>{item.agent_summary ? "调查建议与备选操作" : "备选处置操作"}</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body ch-form-stack" style={{ gap: 10 }}>
            {item.agent_summary && <MarkdownView content={item.agent_summary} />}
            {secondaryActionKind && (
              <div className="ch-action-with-hint" style={{ justifyContent: "flex-end" }}>
                {secondaryActionKind === "restart" ? (
                  <ActionButton size="sm" disabled={!!restartDisabledReason || restarting} disabledReason={restartDisabledReason} onClick={() => { restartAction.clearError(); setRestartOpen(true); }}>
                    {restarting ? "处理中…" : "改为批准重启服务"}
                  </ActionButton>
                ) : (
                  <ActionButton size="sm" disabled={!!repairDisabledReason || repairing} disabledReason={repairDisabledReason} onClick={() => { repairAction.clearError(); setRepairOpen(true); }}>
                    {repairing ? "启动中…" : "改为发起自动修复"}
                  </ActionButton>
                )}
              </div>
            )}
          </div>
        </details>
      )}

      {!restartOpen && restartAction.error && <ErrorNotice code={restartAction.error} prefix="重启服务失败" action={renderPendingRetry(restartAction)} />}
      {!repairOpen && repairAction.error && <ErrorNotice code={repairAction.error} prefix="发起自动修复失败" action={renderPendingRetry(repairAction)} />}

      <ModalShell
        open={restartOpen}
        size="sm"
        busy={restarting}
        dirty={restartDirty}
        onClose={() => { if (!restarting) { restartAction.clearError(); setRestartOpen(false); } }}
        bodyClassName="ch-form-stack"
        title={<><span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span><span>确认批准重启「{item.environment_id}」服务？</span></>}
        footer={requestClose => (
          <>
            {workerOffline && <span className="ch-field-hint" style={{ marginRight: "auto" }}>Worker 离线，提交将排队。</span>}
            <button type="button" className="ch-btn" disabled={restarting} onClick={requestClose}>取消</button>
            <button type="button" className="ch-btn ch-btn-danger" disabled={restarting || (availableServices.length > 0 && selectedServices.length === 0)} onClick={() => { void runQuickRestart(); }}>
              {restarting ? "提交中…" : "确认批准重启"}
            </button>
          </>
        )}
      >
        <p style={{ margin: 0 }}>将按原镜像重启所选服务，期间对应服务会短暂中断。</p>
        <Callout tone="info">重启成功不会自动关闭故障，系统会继续等待健康探测连续通过恢复窗口后再确认恢复。</Callout>
        {availableServices.length > 0 && (
          <div className="ch-stack-xs" style={{ gap: 6 }}>
            {availableServices.map(name => (
              <label key={name} className="ch-check" style={{ fontSize: 13 }}>
                <input type="checkbox" checked={selectedServices.includes(name)} disabled={restarting} onChange={() => toggleService(name)} />
                <span className="ch-mono">{name}</span>
                {item.affected_services?.includes(name) && <span className="ch-code-tag">受影响</span>}
              </label>
            ))}
            {selectedServices.length === 0 && <span className="ch-muted" style={{ fontSize: 12 }}>请至少选择一个要重启的服务。</span>}
          </div>
        )}
        {restartAction.error && <ErrorNotice code={restartAction.error} prefix="重启服务失败" action={renderPendingRetry(restartAction)} />}
      </ModalShell>

      <ModalShell
        open={repairOpen}
        size="md"
        busy={repairing}
        dirty={repairDirty}
        onClose={() => { if (!repairing) { repairAction.clearError(); setRepairOpen(false); setCriteria(""); } }}
        bodyClassName="ch-form-stack"
        title={`基于线上版本为「${item.environment_id}」发起自动修复？`}
        footer={requestClose => (
          <>
            {workerOffline && <span className="ch-field-hint" style={{ marginRight: "auto" }}>Worker 离线，提交将排队。</span>}
            <button type="button" className="ch-btn" disabled={repairing} onClick={requestClose}>取消</button>
            <button type="button" className="ch-btn ch-btn-primary" disabled={repairing} onClick={() => { void runQuickRepair(); }}>
              {repairing ? "提交中…" : "确认发起自动修复"}
            </button>
          </>
        )}
      >
        <p style={{ margin: 0 }}>将基于当前线上版本创建修复任务并开始处理。</p>
        <label className="ch-field">
          <span className="ch-field-label">补充验收要求（可选）</span>
          <textarea className="ch-textarea" rows={3} maxLength={2048} disabled={repairing} placeholder="留空则按故障现场与诊断结论自动生成验收说明" value={criteria} onChange={e => setCriteria(e.target.value)} />
        </label>
        {repairAction.error && <ErrorNotice code={repairAction.error} prefix="发起自动修复失败" action={renderPendingRetry(repairAction)} />}
      </ModalShell>
    </article>
  );
}

export function AttentionInboxCard({
  hub, item, nav,
}: {
  hub: Hub;
  item: InboxTaskAttention;
  nav: AppNavigation;
}) {
  const { isExpert } = useUxMode();
  const resumeAction = useCommandAction(hub);
  const { attention } = item;
  const resumeLock = `task:${item.task_id}:resume`;
  const resuming = resumeAction.isRunning("resume");
  const liveResumePending = resumeAction.pendingConflict
    ? hub.pending.find(p => p.idempotency_key === resumeAction.pendingConflict!.idempotency_key) ?? null
    : null;
  const hasRevisions = typeof item.version === "number"
    && typeof item.control_revision === "number"
    && typeof item.input_validity_revision === "number";

  const resumeTask = async () => {
    if (!hasRevisions || resuming) return;
    const outcome = await resumeAction.run(`${taskPath(item.task_id)}/resume`, {
      expected_version: item.version,
      expected_control_revision: item.control_revision,
      expected_input_validity_revision: item.input_validity_revision,
    }, "POST", { actionKey: "resume", lockKey: resumeLock });
    if (outcome.ok) void hub.refreshInbox();
  };

  const isVerificationRelated = item.state !== "completed"
    && (attention.kind === "blocked" || attention.kind === "failed" || attention.kind === "rework_limit");

  const openAction = () => {
    if (attention.kind === "human_decision" || attention.kind === "human_handoff") nav.openTask(item.task_id, "agent");
    else if (attention.kind === "human_test") nav.openTask(item.task_id, "human_test");
    else if (attention.kind === "merge_conflict") nav.openMergeQueue(undefined, item.task_id);
    else nav.openTask(item.task_id);
  };

  const actionLabel =
    attention.kind === "human_decision" ? "去回复"
      : attention.kind === "human_handoff" ? "工作区交接"
        : attention.kind === "operation_unknown" ? "核对结果"
          : attention.kind === "merge_conflict" ? "处理冲突"
            : "前往处理";

  const resumeDisabledReason = hub.whyCannot("task.command", resumeLock)
    ?? (item.state === "paused" && item.input_status && item.input_status !== "valid"
      ? "请先在工作区确认人工交还的改动，再恢复任务" : undefined);

  const canResume = attention.kind === "paused" && hasRevisions;
  const tone = attention.kind === "failed" ? "danger" : "warn";

  return (
    <article className="ch-inbox-row">
      <div className="ch-inbox-row-main">
        <div className="ch-inbox-row-body">
          <div className="ch-inbox-row-top">
            <span className={`ch-inbox-dot ${tone}`} aria-hidden="true" />
            <span className={`ch-inbox-kind-pill ${tone}`}>
              {formatTaskAttentionLabel(attention, item.state)}
            </span>
            <h3 className="ch-inbox-row-title">{item.title}</h3>
          </div>

          <div className="ch-inbox-row-sub">
            <span className="ch-inbox-sub-desc" title={attention.summary}>{attention.summary}</span>
          </div>
        </div>

        <div className="ch-inbox-row-actions">
          {isVerificationRelated && (
            <button type="button" className="ch-btn ch-btn-sm ch-btn-ghost" onClick={() => nav.openTask(item.task_id, "verification")}>
              验收明细
            </button>
          )}
          {item.state === "completed" && item.delivery_id && (
            <button type="button" className="ch-btn ch-btn-sm ch-btn-ghost" onClick={() => nav.openDelivery(item.delivery_id!)}>
              交付进度
            </button>
          )}
          <button
            type="button"
            className={`ch-btn ch-btn-sm ${canResume ? "ch-btn-ghost" : "ch-btn-primary"}`}
            onClick={openAction}
          >
            <span>{actionLabel}</span>
            {!canResume && <IconArrowUpRight size={12} />}
          </button>
          {canResume && (
            <ActionButton size="sm" variant="primary" disabled={!!resumeDisabledReason || resuming} disabledReason={resumeDisabledReason} onClick={() => { void resumeTask(); }}>
              <IconPlay size={11} />
              <span>{resuming ? "恢复中…" : "恢复任务"}</span>
            </ActionButton>
          )}
        </div>
      </div>

      {isExpert && (
        <div className="ch-inbox-row-extra">
          <IdChip value={item.task_id} label="任务 ID" onClick={() => nav.openTask(item.task_id)} />
          {item.delivery_id && <IdChip value={item.delivery_id} label="交付 ID" onClick={() => nav.openDelivery(item.delivery_id!)} />}
        </div>
      )}

      {resumeAction.error && (
        <ErrorNotice
          code={resumeAction.error}
          prefix="恢复任务失败"
          action={liveResumePending ? (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={hub.isBusy(`retry:${liveResumePending.idempotency_key}`)}
              onClick={() => {
                void hub.retry(liveResumePending).then(outcome => {
                  if (outcome.ok) resumeAction.clearError();
                  else if (outcome.error) resumeAction.setError(outcome.error);
                });
              }}
            >
              {hub.isBusy(`retry:${liveResumePending.idempotency_key}`) ? "核对中…" : "核对结果"}
            </button>
          ) : undefined}
        />
      )}
    </article>
  );
}

export function HumanTestInboxCard({ item, nav }: { item: InboxHumanTest; nav: AppNavigation }) {
  const { isExpert } = useUxMode();
  return (
    <article className="ch-inbox-row">
      <div className="ch-inbox-row-main">
        <div className="ch-inbox-row-body">
          <div className="ch-inbox-row-top">
            <span className="ch-inbox-dot info" aria-hidden="true" />
            <span className="ch-inbox-kind-pill info">待人测</span>
            <h3 className="ch-inbox-row-title">{item.title}</h3>
            {item.session_state && <StatusBadge value={item.session_state} />}
          </div>

          <div className="ch-inbox-row-sub">
            <span className="ch-inbox-sub-desc" title={item.summary}>{item.summary}</span>
            {!item.can_conclude && <span>仅查看权限</span>}
          </div>
        </div>

        <div className="ch-inbox-row-actions">
          <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => nav.openTask(item.task_id, "human_test")}>
            <span>进入人测</span>
            <IconArrowUpRight size={12} />
          </button>
        </div>
      </div>

      {isExpert && (
        <div className="ch-inbox-row-extra">
          <IdChip value={item.task_id} label="任务 ID" onClick={() => nav.openTask(item.task_id, "human_test")} />
          {item.delivery_id && <IdChip value={item.delivery_id} label="交付 ID" onClick={() => nav.openDelivery(item.delivery_id!)} />}
        </div>
      )}
    </article>
  );
}
