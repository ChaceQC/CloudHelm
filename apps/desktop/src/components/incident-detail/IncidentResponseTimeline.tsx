import type { AppNavigation } from "../../lib/navigation";
import {
  explainCode,
  INCIDENT_REMEDIATION_STATUS_LABELS,
  INCIDENT_RESPONSE_KIND_LABELS,
  INCIDENT_RESPONSE_ORIGIN_LABELS,
} from "../../lib/status";
import { useUxMode } from "../../lib/uxMode";
import type { IncidentRemediationStateView, IncidentResponseItemView } from "../../types";
import { ActionButton, Callout, IdChip, KeyValueGrid, StatusBadge, TimeText } from "../Primitives";

const ACTIVE_REMEDIATION_STATUSES = new Set([
  "active",
  "waiting_action",
  "waiting_observation",
  "waiting_human",
]);

export function hasActiveOrUsedRemediation(remediation: IncidentRemediationStateView): boolean {
  const totalActions =
    remediation.investigate_count
    + remediation.restart_count
    + remediation.rollback_count
    + remediation.repair_count
    + remediation.rework_attempts_used;
  if (totalActions > 0) return true;
  if (remediation.last_action_kind || remediation.pending_target_id || remediation.pending_todo_kind) {
    return true;
  }
  return ACTIVE_REMEDIATION_STATUSES.has(remediation.status);
}

function formatStopReason(reason: string): string {
  const explained = explainCode(reason);
  return explained.hint ? `${explained.title}（${explained.hint}）` : explained.title;
}

export function RemediationCard({
  remediation,
  nav,
}: {
  remediation: IncidentRemediationStateView;
  nav: AppNavigation;
}) {
  const statusLabel = INCIDENT_REMEDIATION_STATUS_LABELS[remediation.status] ?? remediation.status;
  const budgetText = remediation.repair_budget_amount
    ? `已用 ${remediation.repair_budget_spent} / 上限 ${remediation.repair_budget_amount} ${remediation.repair_budget_currency ?? ""}`.trim()
    : `已用 ${remediation.repair_budget_spent}`;

  return (
    <section className="ch-card ch-form-stack">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">自动处置进度</h3>
        <StatusBadge value={remediation.status} label={statusLabel} />
        <span className="ch-field-hint ch-ml-auto">
          更新于 <TimeText value={remediation.updated_at} />
        </span>
      </div>

      {(remediation.stop_reason || remediation.status === "stopped" || remediation.status === "waiting_human") && (
        <Callout
          tone={remediation.status === "stopped" ? "warn" : "info"}
          title={remediation.status === "stopped" ? "自动处置已停止，请人工接手" : "等待人工处理"}
        >
          {remediation.stop_reason
            ? formatStopReason(remediation.stop_reason)
            : "当前步骤需要有权限的成员确认或手动继续处理。"}
        </Callout>
      )}

      <KeyValueGrid items={[
        {
          label: "动作已用次数",
          value: `调查 ${remediation.investigate_count} · 重启 ${remediation.restart_count} · 回滚 ${remediation.rollback_count} · 修复 ${remediation.repair_count}`,
        },
        {
          label: "自动返工进度",
          value: `${remediation.rework_attempts_used} / ${remediation.rework_attempts_limit} 次`,
        },
        { label: "自动修复预算", value: budgetText },
        ...(remediation.last_action_kind ? [{
          label: "最近动作",
          value: (
            <>
              {INCIDENT_RESPONSE_KIND_LABELS[remediation.last_action_kind] ?? remediation.last_action_kind}
              {remediation.last_response_id && <> · <IdChip value={remediation.last_response_id} /></>}
            </>
          ),
        }] : []),
        ...(remediation.pending_todo_kind || remediation.pending_target_id ? [{
          label: "当前等待项",
          value: (
            <div className="ch-row ch-row-wrap">
              {remediation.pending_todo_kind && <span>{remediation.pending_todo_kind}</span>}
              {remediation.pending_target_id && (
                <IdChip
                  value={remediation.pending_target_id}
                  onClick={() => {
                    if (remediation.last_action_kind === "repair" || remediation.last_action_kind === "backmerge") {
                      nav.openTask(remediation.pending_target_id!);
                    } else if (remediation.last_action_kind === "rollback") {
                      nav.openPlan(remediation.pending_target_id!);
                    } else {
                      nav.openOperation({ operationId: remediation.pending_target_id!, autoQuery: true });
                    }
                  }}
                />
              )}
            </div>
          ),
        }] : []),
      ]} />
    </section>
  );
}

export function IncidentResponseTimeline({
  responses,
  nav,
  onJumpInvestigation,
  onJumpRestarts,
}: {
  responses: IncidentResponseItemView[];
  nav: AppNavigation;
  onJumpInvestigation: () => void;
  onJumpRestarts: () => void;
}) {
  const { isExpert } = useUxMode();
  if (responses.length === 0) return null;

  const openTarget = (item: IncidentResponseItemView) => {
    if (item.target_kind === "task") nav.openTask(item.target_id);
    else if (item.target_kind === "deployment_plan") nav.openPlan(item.target_id);
    else if (item.target_kind === "agent_run") onJumpInvestigation();
    else if (item.target_kind === "restart_operation" || item.target_kind === "restore_operation") {
      nav.openOperation({ operationId: item.target_id, autoQuery: true });
    }
  };

  const targetActionLabel = (item: IncidentResponseItemView): string => {
    if (item.target_kind === "task") return "查看任务";
    if (item.target_kind === "deployment_plan") return "查看部署计划";
    if (item.target_kind === "agent_run") return "定位调查轮次";
    if (item.target_kind === "restart_operation") return "查看重启操作";
    if (item.target_kind === "restore_operation") return "查看恢复操作";
    return "查看详情";
  };

  return (
    <section className="ch-card ch-form-stack">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">处置时间线（{responses.length}）</h3>
      </div>

      <div className="ch-table-wrap">
        <table className="ch-table">
          <thead>
            <tr>
              <th>处置类型</th>
              <th>来源与发起人</th>
              <th>时间</th>
              <th>实时状态与详情</th>
              <th>关联对象</th>
            </tr>
          </thead>
          <tbody>
            {responses.map(item => {
              const actorLabel = item.created_by_display_name
                ?? item.created_by
                ?? (item.origin === "automatic" ? "系统自动" : "—");
              return (
                <tr key={item.response_id}>
                  <td>
                    <strong>{INCIDENT_RESPONSE_KIND_LABELS[item.kind] ?? item.kind}</strong>
                    {isExpert && <div className="ch-field-hint ch-mono">{item.response_id}</div>}
                  </td>
                  <td>
                    <span className="ch-code-tag">{INCIDENT_RESPONSE_ORIGIN_LABELS[item.origin] ?? item.origin}</span>
                    <div className="ch-mt-xs" title={item.created_by ?? undefined}>{actorLabel}</div>
                  </td>
                  <td>
                    <div><TimeText value={item.created_at} /></div>
                    {item.finished_at && <div className="ch-field-hint">结束于 <TimeText value={item.finished_at} /></div>}
                  </td>
                  <td>
                    <div className="ch-row ch-row-wrap">
                      <StatusBadge value={item.live_status} />
                      {item.target_services && item.target_services.length > 0 && (
                        <span className="ch-mono">{item.target_services.join("、")}</span>
                      )}
                    </div>
                    {(item.summary || item.live_detail) && (
                      <div className="ch-field-hint ch-mt-xs">{item.summary ?? item.live_detail}</div>
                    )}
                  </td>
                  <td>
                    <div className="ch-btn-group">
                      {isExpert && <IdChip value={item.target_id} onClick={() => openTarget(item)} />}
                      <ActionButton size="sm" onClick={() => openTarget(item)}>
                        {targetActionLabel(item)}
                      </ActionButton>
                      {item.target_kind === "restart_operation" && (
                        <button type="button" className="ch-btn ch-btn-sm" onClick={onJumpRestarts}>
                          定位重启区
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </section>
  );
}
