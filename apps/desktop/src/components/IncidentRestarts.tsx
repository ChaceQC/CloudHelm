import { useEffect, useState } from "react";
import { type IncidentQueryResult, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import { useCommandAction } from "../lib/useCommandAction";
import "../styles/phase4-ops-settings.css";
import type { IncidentView, PendingCommand, RestartListView, RestartOperationView, RestartStatus } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const restartStates: Record<RestartStatus, string> = {
  pending: "待审批",
  approved: "已批准，等待节点执行",
  expired: "已过期",
  invalidated: "计划已失效",
  issued: "已发执行许可，等待节点上报",
  unknown: "结果待核对",
  succeeded: "服务重启成功",
  not_started: "未开始重启",
};

const serviceStateLabels: Record<string, string> = {
  running: "运行中",
  stopped: "已停止",
  completed: "已完成",
};

export interface IncidentRestartProps {
  hub: Hub;
  nav: AppNavigation;
  incident: IncidentView;
  route: string;
  reload: number;
  services?: string[];
  /** 父组件已拉取时透传，避免重复请求 /restarts。 */
  restartsQuery?: IncidentQueryResult<RestartListView>;
  releaseMissing?: boolean;
  onChanged?: () => void;
}

export function IncidentRestarts(props: IncidentRestartProps) {
  const { hub, route, reload, incident, services = [], restartsQuery, releaseMissing = false, onChanged } = props;
  const availableServices = services.length > 0 ? services : (incident.affected_services ?? []);
  const [selectedServices, setSelectedServices] = useState<string[]>(() => {
    const affected = (incident.affected_services ?? []).filter(s => availableServices.includes(s));
    return affected.length > 0 ? affected : availableServices.slice(0, 1);
  });
  const [selected, setSelected] = useState({ id: "", index: 0 });
  const fallback = useIncidentQuery<RestartListView>(hub, route + "/restarts", reload, restartsQuery === undefined);
  const query = restartsQuery ?? fallback;
  const { data, error, refreshError, reload: reloadList } = query;
  const requestAction = useCommandAction(hub);
  const requestLockKey = `incident:${incident.incident_id}:request-restart`;
  const requesting = requestAction.isRunning(requestLockKey);

  useEffect(() => {
    setSelectedServices(prev => {
      const valid = prev.filter(s => availableServices.includes(s));
      if (valid.length > 0) return valid;
      const affected = (incident.affected_services ?? []).filter(s => availableServices.includes(s));
      return affected.length > 0 ? affected : availableServices.slice(0, 1);
    });
  }, [incident.incident_id, availableServices.join(",")]);

  useEffect(() => {
    requestAction.clearError();
  }, [incident.incident_id]);

  if (error && !data) {
    return (
      <ErrorNotice
        code={error}
        prefix="查询重启申请失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadList}>重试</button>}
      />
    );
  }
  if (!data) return <p className="ch-muted">正在查询重启申请…</p>;

  const pending = data.items.some(item => ["pending", "approved", "issued", "unknown"].includes(item.status));
  const canRequest = Boolean(data.can_request) && hub.can("incident.request", requestLockKey);
  const disabled = (
    incident.status === "observing"
      ? "服务已进入恢复观察期，暂无需重启"
      : incident.status !== "investigating"
        ? "只有排查中的故障可以申请重启"
        : releaseMissing
          ? "故障发生时未关联线上版本，无法按原镜像重启"
          : pending
            ? "已有申请待处理，请先核对原操作"
            : availableServices.length === 0
              ? "当前环境暂无可重启的服务"
              : selectedServices.length === 0
                ? "请至少选择一个要重启的服务"
                : !data.can_request
                  ? "当前账号没有「申请重启、创建修复任务和申请应急预算」权限"
                  : hub.whyCannot("incident.request", requestLockKey)
  );

  const toggleService = (name: string) => {
    setSelectedServices(prev => prev.includes(name) ? prev.filter(s => s !== name) : [...prev, name]);
  };

  const requestPending: PendingCommand | null = requestAction.pendingConflict
    ? hub.pending.find(p => p.idempotency_key === requestAction.pendingConflict?.idempotency_key) ?? null
    : null;
  const retryingRequest = Boolean(requestPending && hub.isBusy(`retry:${requestPending.idempotency_key}`));

  const handleRetryRequest = async () => {
    if (!requestPending) return;
    const outcome = await hub.retry(requestPending);
    if (outcome.ok) {
      requestAction.clearError();
      reloadList();
      onChanged?.();
      const opId = outcome.receipt?.result?.operation_id;
      if (typeof opId === "string" && opId) {
        setSelected(prev => ({ id: opId, index: prev.index + 1 }));
      }
    } else if (outcome.error) {
      requestAction.setError(outcome.error);
    }
  };

  return (
    <>
      <section className="ch-card" id="incident-restarts">
        <div className="ch-events-toolbar">
          <h3 className="ch-section-title">按原镜像重启服务</h3>
          {data.can_request && (
            <ActionButton
              size="sm"
              disabled={!canRequest || !!disabled || requesting}
              disabledReason={disabled}
              onClick={() => {
                void (async () => {
                  const outcome = await requestAction.run(
                    route + "/restarts",
                    {
                      incident_revision: incident.revision,
                      services: selectedServices,
                    },
                    "POST",
                    { lockKey: requestLockKey },
                  );
                  if (outcome.ok) {
                    reloadList();
                    onChanged?.();
                    const opId = outcome.receipt?.result?.operation_id;
                    if (typeof opId === "string" && opId) {
                      setSelected(prev => ({ id: opId, index: prev.index + 1 }));
                    }
                  }
                })();
              }}
            >
              {requesting ? "提交中…" : "申请重启所选服务"}
            </ActionButton>
          )}
        </div>
        <p className="ch-muted" style={{ margin: 0 }}>重启期间所选服务的请求处理会短暂中断。</p>

        {refreshError && (
          <ErrorNotice
            tone="warn"
            code={refreshError}
            prefix="刷新重启申请失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadList}>重试</button>}
          />
        )}
        {requestAction.error && (
          <ErrorNotice
            code={requestAction.error}
            prefix="申请重启失败"
            action={requestPending ? (
              <ActionButton
                type="button"
                size="sm"
                disabled={retryingRequest}
                onClick={() => { void handleRetryRequest(); }}
              >
                {retryingRequest ? "核对中…" : "核对结果"}
              </ActionButton>
            ) : undefined}
          />
        )}

        {data.can_request && availableServices.length > 0 && (
          <div style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "center", paddingBottom: 4 }}>
            <span className="ch-field-label" style={{ margin: 0 }}>选择服务：</span>
            {availableServices.map(name => (
              <label key={name} className="ch-check" style={{ fontSize: 13 }}>
                <input
                  type="checkbox"
                  checked={selectedServices.includes(name)}
                  disabled={requesting}
                  onChange={() => toggleService(name)}
                />
                <span className="ch-mono">{name}</span>
                {incident.affected_services?.includes(name) && <span className="ch-code-tag">受影响</span>}
              </label>
            ))}
          </div>
        )}

        {!data.items.length && <p className="ch-muted" style={{ margin: 0 }}>暂无重启申请</p>}
        {data.items.map(item => (
          <div className="ch-events-toolbar" key={item.operation_id}>
            <IdChip value={item.operation_id} />
            <span className="ch-code-inline">{item.plan.services.join("、")}</span>
            <TimeText value={item.created_at} />
            <StatusBadge value={item.status} label={restartStates[item.status]} domain="incident" />
            <ActionButton size="sm" onClick={() => setSelected(prev => ({ id: item.operation_id, index: prev.index + 1 }))}>
              {selected.id === item.operation_id ? "刷新原操作" : "核对原操作"}
            </ActionButton>
          </div>
        ))}
      </section>
      {selected.id && (
        <RestartDetails
          key={selected.id}
          {...props}
          reload={reload + selected.index}
          operationId={selected.id}
          canApprove={data.can_approve}
          onApproved={() => {
            reloadList();
            onChanged?.();
          }}
        />
      )}
    </>
  );
}

function RestartDetails({
  hub,
  nav,
  route,
  incident,
  reload,
  operationId,
  canApprove,
  onApproved,
}: IncidentRestartProps & { operationId: string; canApprove: boolean; onApproved: () => void }) {
  const path = route + "/restarts/" + encodeURIComponent(operationId);
  const { data, error, refreshError, reload: reloadDetail } = useIncidentQuery<RestartOperationView>(hub, path, reload);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const approveAction = useCommandAction(hub);
  const approveLockKey = `incident:${incident.incident_id}:approve-restart:${operationId}`;
  const approving = approveAction.isRunning(approveLockKey);

  if (error && !data) {
    return (
      <ErrorNotice
        code={error}
        prefix="查询原重启操作失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadDetail}>重试</button>}
      />
    );
  }
  if (!data) return <p className="ch-muted">正在核对重启计划和节点上报结果…</p>;

  const { plan, result, status, approved_by, approved_at, requested_by, created_at } = data;
  const changed = incident.revision !== plan.incident_revision || incident.status !== "investigating";
  const reason = changed
    ? "故障已变化，请重新核对现场"
    : !canApprove
      ? "当前账号没有「批准重启、紧急排序和应急预算」权限"
      : hub.whyCannot("incident.approve", approveLockKey);

  const approvePending: PendingCommand | null = approveAction.pendingConflict
    ? hub.pending.find(p => p.idempotency_key === approveAction.pendingConflict?.idempotency_key) ?? null
    : null;
  const retryingApprove = Boolean(approvePending && hub.isBusy(`retry:${approvePending.idempotency_key}`));

  const handleRetryApprove = async () => {
    if (!approvePending) return;
    const outcome = await hub.retry(approvePending);
    if (outcome.ok) {
      approveAction.clearError();
      setConfirmOpen(false);
      reloadDetail();
      onApproved();
    } else if (outcome.error) {
      approveAction.setError(outcome.error);
    }
  };

  return (
    <section className="ch-card">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">重启计划 <IdChip value={operationId} /></h3>
        <StatusBadge value={status} label={restartStates[status]} domain="incident" />
      </div>
      {refreshError && (
        <ErrorNotice
          tone="warn"
          code={refreshError}
          prefix="刷新重启计划失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadDetail}>重试</button>}
        />
      )}
      <Callout tone={status === "pending" ? "warn" : "neutral"} title="重启影响">{plan.impact}</Callout>
      <KeyValueGrid items={[
        { label: "申请人", value: requested_by },
        { label: "申请时间", value: <TimeText value={created_at} /> },
        { label: "计划有效期至", value: <TimeText value={plan.expires_at} mode={status === "pending" ? "countdown" : "auto"} /> },
        { label: "目标环境", value: <>{plan.binding.environment_id} · r{plan.environment_revision}</> },
        { label: "目标机", value: <IdChip value={plan.binding.target_id} /> },
        { label: "目标服务", value: <span className="ch-mono">{plan.services.join("、")}</span> },
        { label: "发布版本", value: <IdChip value={plan.release_id} onClick={() => nav.openRelease(plan.release_id)} /> },
        { label: "配置", value: <IdChip value={plan.config_revision_id} onClick={() => nav.openObject(plan.config_revision_id)} /> },
        { label: "数据库修订", value: plan.database_revision ?? "无数据库" },
        {
          label: "来源部署",
          value: <IdChip value={plan.deployment_id} onClick={() =>
            nav.openOperation({ kind: "deployment", operationId: plan.deployment_id, autoQuery: true })} />,
        },
        { label: "现场观测", value: <IdChip value={plan.observation_id} /> },
        { label: "计划摘要", value: <IdChip value={data.plan_digest} /> },
      ]} />

      <div className="ch-table-wrap">
        <table className="ch-table">
          <thead>
            <tr>
              <th>服务</th>
              <th>申请时状态</th>
              <th>计划镜像</th>
              {result && <th>节点核对镜像</th>}
            </tr>
          </thead>
          <tbody>
            {plan.services.map(svc => (
              <tr key={svc}>
                <td className="ch-mono">{svc}</td>
                <td>{serviceStateLabels[plan.service_states[svc]] ?? plan.service_states[svc]}</td>
                <td><IdChip value={plan.loaded_image_ids[svc]} /></td>
                {result && <td><IdChip value={result.loaded_image_ids?.[svc]} /></td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {status === "pending" && canApprove && (
        <div className="ch-btn-group">
          <ActionButton
            variant="danger"
            disabled={!!reason || approving}
            disabledReason={reason}
            onClick={() => {
              approveAction.clearError();
              setConfirmOpen(true);
            }}
          >
            {approving ? "批准中…" : "批准按原镜像重启"}
          </ActionButton>
          {reason && <span className="ch-muted">{reason}</span>}
        </div>
      )}
      {approved_by && <div>{approved_by} 已批准 · <TimeText value={approved_at} /></div>}
      {status === "unknown" && <Callout tone="warn">原操作结果尚未核清，请等待目标机上报，勿重复重启。</Callout>}
      {result && (
        <KeyValueGrid items={[
          { label: "节点核对时间", value: <TimeText value={result.observed_at} /> },
          { label: "重启前摘要", value: <IdChip value={result.before_digest} /> },
          { label: "重启后摘要", value: <IdChip value={result.after_digest} /> },
        ]} />
      )}

      <ConfirmDialog
        open={confirmOpen}
        title={`确认批准重启「${plan.binding.environment_id}」服务？`}
        confirmLabel="确认批准重启"
        danger
        busy={approving}
        description={
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>
              即将批准按原镜像重启服务 <strong className="ch-mono">{plan.services.join("、")}</strong>，重启期间对应服务会短暂中断。
            </p>
            <p className="ch-muted" style={{ margin: 0 }}>重启影响：{plan.impact}</p>
            {approveAction.error && (
              <ErrorNotice
                code={approveAction.error}
                prefix="批准重启失败"
                action={approvePending ? (
                  <ActionButton
                    type="button"
                    size="sm"
                    disabled={retryingApprove}
                    onClick={() => { void handleRetryApprove(); }}
                  >
                    {retryingApprove ? "核对中…" : "核对结果"}
                  </ActionButton>
                ) : undefined}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (approving) return;
          approveAction.clearError();
          setConfirmOpen(false);
        }}
        onConfirm={() => {
          void (async () => {
            const outcome = await approveAction.run(
              path + "/approve",
              { plan_digest: data.plan_digest },
              "POST",
              { lockKey: approveLockKey },
            );
            if (outcome.ok) {
              setConfirmOpen(false);
              reloadDetail();
              onApproved();
            }
          })();
        }}
      />
    </section>
  );
}
