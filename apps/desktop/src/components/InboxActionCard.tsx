import { useEffect, useState } from "react";
import { objectPath, taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { statusInfo, TASK_ATTENTION_LABELS } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import type { EnvironmentView, InboxHumanTest, InboxIncidentAction, InboxTaskAttention } from "../types";
import type { Hub } from "../useHub";
import { IconAlert, IconArrowUpRight, IconChevronDown, IconPlay, IconShieldAlert } from "./Icons";
import { MarkdownView } from "./MarkdownView";
import { ModalShell } from "./ModalShell";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

export { ApprovalInboxCard, ConfigNeededInboxCard } from "./InboxDeliveryCards";
export { MissingConfigForm } from "./MissingConfigForm";

const SUGGESTED_LABELS: Record<InboxIncidentAction["suggested_action"], string> = {
  request_restart: "建议重启服务",
  request_rollback: "建议回滚版本",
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
      actionKey: "restart",
      lockKey: restartLock,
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
      actionKey: "repair",
      lockKey: repairLock,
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
            value={item.status}
            domain="incident"
            label={item.status === "observing" ? "服务已恢复，观察中" : SUGGESTED_LABELS[item.suggested_action]}
          />
        </div>
        <div className="ch-action-with-hint">
          {workerOffline && primaryActionKind !== null && (
            <span className="ch-worker-pill">
              <span className="ch-worker-pill-dot" />
              Worker 离线，提交将排队
            </span>
          )}
          <div className="ch-btn-group">
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openIncident(item.incident_id)}>
              <span>查看详情</span>
              <IconArrowUpRight size={12} />
            </button>
            {primaryActionKind === "restart" && (
              <ActionButton
                size="sm"
                variant="danger"
                disabled={!!restartDisabledReason || restarting}
                disabledReason={restartDisabledReason}
                onClick={() => {
                  restartAction.clearError();
                  setRestartOpen(true);
                }}
              >
                {restarting ? "处理中…" : "批准重启服务"}
              </ActionButton>
            )}
            {primaryActionKind === "rollback" && (
              <ActionButton
                size="sm"
                variant="primary"
                onClick={() => nav.openDeploy(item.binding_id, "environments")}
              >
                前往环境回滚
              </ActionButton>
            )}
            {primaryActionKind === "repair" && (
              <ActionButton
                size="sm"
                variant="primary"
                disabled={!!repairDisabledReason || repairing}
                disabledReason={repairDisabledReason}
                onClick={() => {
                  repairAction.clearError();
                  setRepairOpen(true);
                }}
              >
                {repairing ? "启动中…" : "发起自动修复"}
              </ActionButton>
            )}
          </div>
        </div>
      </div>

      <p className="ch-inbox-summary">{item.diagnosis_summary}</p>

      <div className="ch-inbox-meta-row">
        <span>环境 <strong>{item.environment_id}</strong></span>
        {item.affected_services && item.affected_services.length > 0 && (
          <span>受影响服务 <strong className="ch-mono">{item.affected_services.join("、")}</strong></span>
        )}
        <span>发现于 <TimeText value={item.opened_at} /></span>
        {item.release_id && (
          <IdChip value={item.release_id} label="线上版本" onClick={() => nav.openRelease(item.release_id!)} />
        )}
        {item.delivery_id && (
          <IdChip value={item.delivery_id} label="交付" onClick={() => nav.openDelivery(item.delivery_id!)} />
        )}
        {item.investigation_state && (
          <StatusBadge
            value={item.investigation_state}
            domain="run"
            label={`运维 Agent 调查 · ${statusInfo(item.investigation_state, "run").label}`}
          />
        )}
      </div>

      {(item.agent_summary || secondaryActionKind) && (
        <details className="ch-disclosure">
          <summary>
            <span>{item.agent_summary ? "运维 Agent 调查建议与备选操作" : "备选处置操作"}</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body ch-form-stack" style={{ gap: 10 }}>
            {item.agent_summary && <MarkdownView content={item.agent_summary} />}
            {secondaryActionKind && (
              <div className="ch-action-with-hint" style={{ justifyContent: "flex-end" }}>
                {secondaryActionKind === "restart" ? (
                  <ActionButton
                    size="sm"
                    disabled={!!restartDisabledReason || restarting}
                    disabledReason={restartDisabledReason}
                    onClick={() => {
                      restartAction.clearError();
                      setRestartOpen(true);
                    }}
                  >
                    {restarting ? "处理中…" : "改为批准重启服务"}
                  </ActionButton>
                ) : (
                  <ActionButton
                    size="sm"
                    disabled={!!repairDisabledReason || repairing}
                    disabledReason={repairDisabledReason}
                    onClick={() => {
                      repairAction.clearError();
                      setRepairOpen(true);
                    }}
                  >
                    {repairing ? "启动中…" : "改为发起自动修复"}
                  </ActionButton>
                )}
              </div>
            )}
          </div>
        </details>
      )}

      {!restartOpen && restartAction.error && (
        <ErrorNotice code={restartAction.error} prefix="重启服务失败" action={renderPendingRetry(restartAction)} />
      )}
      {!repairOpen && repairAction.error && (
        <ErrorNotice code={repairAction.error} prefix="发起自动修复失败" action={renderPendingRetry(repairAction)} />
      )}

      <ModalShell
        open={restartOpen}
        size="sm"
        busy={restarting}
        dirty={restartDirty}
        onClose={() => {
          if (!restarting) {
            restartAction.clearError();
            setRestartOpen(false);
          }
        }}
        bodyClassName="ch-form-stack"
        title={
          <>
            <span style={{ color: "var(--danger-fg)", display: "inline-flex" }}><IconAlert size={16} /></span>
            <span>确认批准重启「{item.environment_id}」服务？</span>
          </>
        }
        footer={requestClose => (
          <>
            {workerOffline && (
              <span className="ch-field-hint" style={{ marginRight: "auto" }}>
                Worker 离线，提交将排队。
              </span>
            )}
            <button type="button" className="ch-btn" disabled={restarting} onClick={requestClose}>
              取消
            </button>
            <button
              type="button"
              className="ch-btn ch-btn-danger"
              disabled={restarting || (availableServices.length > 0 && selectedServices.length === 0)}
              onClick={() => { void runQuickRestart(); }}
            >
              {restarting ? "提交中…" : "确认批准重启"}
            </button>
          </>
        )}
      >
        <p style={{ margin: 0 }}>将按原镜像重启所选服务，期间对应服务会短暂中断。</p>
        <Callout tone="info">
          重启成功不会自动关闭故障，系统会继续等待健康探测连续通过恢复窗口后再确认恢复。
        </Callout>
        {availableServices.length > 0 && (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {availableServices.map(name => (
              <label key={name} className="ch-check" style={{ fontSize: 13 }}>
                <input
                  type="checkbox"
                  checked={selectedServices.includes(name)}
                  disabled={restarting}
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
        {restartAction.error && (
          <ErrorNotice code={restartAction.error} prefix="重启服务失败" action={renderPendingRetry(restartAction)} />
        )}
      </ModalShell>

      <ModalShell
        open={repairOpen}
        size="md"
        busy={repairing}
        dirty={repairDirty}
        onClose={() => {
          if (!repairing) {
            repairAction.clearError();
            setRepairOpen(false);
            setCriteria("");
          }
        }}
        bodyClassName="ch-form-stack"
        title={`基于线上版本为「${item.environment_id}」发起自动修复？`}
        footer={requestClose => (
          <>
            {workerOffline && (
              <span className="ch-field-hint" style={{ marginRight: "auto" }}>
                Worker 离线，提交将排队。
              </span>
            )}
            <button type="button" className="ch-btn" disabled={repairing} onClick={requestClose}>
              取消
            </button>
            <button
              type="button"
              className="ch-btn ch-btn-primary"
              disabled={repairing}
              onClick={() => { void runQuickRepair(); }}
            >
              {repairing ? "提交中…" : "确认发起自动修复"}
            </button>
          </>
        )}
      >
        <p style={{ margin: 0 }}>将基于当前线上版本创建修复任务并开始处理。</p>
        <label className="ch-field">
          <span className="ch-field-label">补充验收要求（可选）</span>
          <textarea
            className="ch-textarea"
            rows={3}
            maxLength={2048}
            disabled={repairing}
            placeholder="留空则按故障现场与诊断结论自动生成验收说明"
            value={criteria}
            onChange={e => setCriteria(e.target.value)}
          />
        </label>
        {repairAction.error && (
          <ErrorNotice code={repairAction.error} prefix="发起自动修复失败" action={renderPendingRetry(repairAction)} />
        )}
      </ModalShell>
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
  const resumeAction = useCommandAction(hub);
  const { attention } = item;
  const workerOffline = hub.stackHealth?.worker.online === false;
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
    }, "POST", {
      actionKey: "resume",
      lockKey: resumeLock,
    });
    if (outcome.ok) void hub.refreshInbox();
  };

  const openAction = () => {
    if (attention.kind === "human_decision" || attention.kind === "human_handoff") {
      nav.openTask(item.task_id, "agent");
    } else if (attention.kind === "human_test") {
      nav.openTask(item.task_id, "human_test");
    } else if (attention.kind === "merge_conflict") {
      nav.openMergeQueue(undefined, item.task_id);
    } else {
      nav.openTask(item.task_id);
    }
  };

  const actionLabel =
    attention.kind === "human_decision" ? "查看选项并回复"
      : attention.kind === "human_handoff" ? "查看工作区交接"
        : attention.kind === "operation_unknown" ? "核对操作结果"
          : attention.kind === "merge_conflict" ? "处理合并冲突"
            : "查看任务";

  const resumeDisabledReason = hub.whyCannot("task.command", resumeLock)
    ?? (item.state === "paused" && item.input_status && item.input_status !== "valid"
      ? "请先在工作区确认人工交还的改动，再恢复任务" : undefined);

  const canResume = attention.kind === "paused" && hasRevisions;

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
        <div className="ch-action-with-hint">
          {workerOffline && canResume && (
            <span className="ch-worker-pill">
              <span className="ch-worker-pill-dot" />
              Worker 离线，提交将排队
            </span>
          )}
          <div className="ch-btn-group">
            <button
              type="button"
              className={`ch-btn ch-btn-sm ${canResume ? "" : "ch-btn-primary"}`}
              onClick={openAction}
            >
              <span>{actionLabel}</span>
              <IconArrowUpRight size={12} />
            </button>
            {canResume && (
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
          </div>
        </div>
      </div>

      <p className="ch-inbox-summary">{attention.summary}</p>
      <div className="ch-inbox-meta-row">
        <span>建议下一步：{attention.next_action}</span>
        {item.delivery_id && (
          <IdChip value={item.delivery_id} label="交付" onClick={() => nav.openDelivery(item.delivery_id!)} />
        )}
        <span className="ch-mono">{shortenId(item.task_id, 10, 4)}</span>
      </div>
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
        {item.delivery_id && (
          <IdChip value={item.delivery_id} label="交付" onClick={() => nav.openDelivery(item.delivery_id!)} />
        )}
        {!item.can_conclude && <span className="ch-muted">当前账号无提交测试结论的权限</span>}
      </div>
    </article>
  );
}
