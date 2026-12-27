import { useEffect, useMemo, useState } from "react";
import { objectPath } from "../api";
import type { IncidentQueryResult } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import "../styles/ops-settings.css";
import type {
  EnvironmentView,
  IncidentResponseItemView,
  IncidentView,
  PendingCommand,
  RestartListView,
} from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconRefresh } from "./Icons";
import { RestartOperationCard } from "./incident-detail/RestartOperationCard";
import {
  findRestartLiveStatus,
  resolveRestartStatus,
  RESTART_SERVICE_STATE_LABELS,
  RESTART_STATUS_LABELS,
} from "./incident-detail/restartStatus";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

export interface IncidentRestartProps {
  hub: Hub;
  nav: AppNavigation;
  incident: IncidentView;
  environmentRevision: number;
  envDetail?: EnvironmentView | null;
  reload: number;
  services?: string[];
  /** 父组件已拉取时透传，避免重复请求 /environments/{binding_id}/restarts。 */
  restartsQuery?: IncidentQueryResult<RestartListView>;
  /** 可选：来自故障详情的统一处置时间线，用于与顶栏保持一致的终态同步。 */
  responses?: IncidentResponseItemView[];
  onChanged?: () => void;
}

export function IncidentRestarts({
  hub,
  nav,
  incident,
  environmentRevision,
  envDetail,
  reload,
  services = [],
  restartsQuery,
  responses,
  onChanged,
}: IncidentRestartProps) {
  const projectId = incident.project_id;
  const bindingId = incident.binding_id;
  const incidentId = incident.incident_id;
  const affectedServices = incident.affected_services ?? [];

  const baseRoute = `${objectPath(projectId, "environments", bindingId)}/restarts`;
  const listRoute = `${baseRoute}?incident_id=${encodeURIComponent(incidentId)}`;
  const envRev = (hub.domainRevs.environmentById[bindingId] ?? 0) + hub.domainRevs.environments;

  const internalQuery = useScopedQuery<RestartListView>({
    hub,
    route: listRoute,
    enabled: restartsQuery === undefined && Boolean(projectId && bindingId),
    resetKey: `${hub.generation ?? ""}\0${listRoute}`,
    deps: [envRev, hub.domainRevs.incidents, reload],
  });

  const data = restartsQuery ? restartsQuery.data : internalQuery.data;
  const error = restartsQuery ? restartsQuery.error : internalQuery.error;
  const refreshError = restartsQuery ? restartsQuery.refreshError : internalQuery.refreshError;
  const reloadList = restartsQuery ? restartsQuery.reload : internalQuery.reload;
  const loading = restartsQuery ? false : (internalQuery.loading || internalQuery.refreshing);

  const selectableServices = useMemo(() => {
    const runtimeServices = envDetail?.runtime?.services;
    if (runtimeServices && Object.keys(runtimeServices).length > 0) {
      const longRunning = Object.values(runtimeServices)
        .filter(svc => svc.state !== "completed" && svc.state !== "missing")
        .map(svc => svc.service);
      if (longRunning.length > 0) return longRunning;
    }
    const obsServices = envDetail?.observation?.state?.services;
    if (obsServices && Object.keys(obsServices).length > 0) {
      const longRunning = Object.entries(obsServices)
        .filter(([, svc]) => svc.state !== "completed")
        .map(([name]) => name);
      if (longRunning.length > 0) return longRunning;
    }
    if (services.length > 0) return services;
    return affectedServices;
  }, [envDetail, services, affectedServices]);

  const [selectedServices, setSelectedServices] = useState<string[]>(() => {
    const affected = affectedServices.filter(s => selectableServices.includes(s));
    return affected.length > 0 ? affected : selectableServices.slice(0, 1);
  });
  const [reason, setReason] = useState("");
  const [selectedOp, setSelectedOp] = useState({ id: "", index: 0 });
  const [quickApproveConfirmOpen, setQuickApproveConfirmOpen] = useState(false);

  const requestAction = useCommandAction(hub);
  const quickApproveAction = useCommandAction(hub);
  const requestLockKey = `incident:${incidentId}:request-restart`;
  const quickApproveLockKey = `incident:${incidentId}:quick-approve-restart`;
  const requesting = requestAction.isRunning(requestLockKey);
  const quickApproving = quickApproveAction.isRunning(quickApproveLockKey);

  useEffect(() => {
    setSelectedServices(prev => {
      const valid = prev.filter(s => selectableServices.includes(s));
      if (valid.length > 0) return valid;
      const affected = affectedServices.filter(s => selectableServices.includes(s));
      return affected.length > 0 ? affected : selectableServices.slice(0, 1);
    });
  }, [bindingId, incidentId, selectableServices.join(",")]);

  useEffect(() => {
    requestAction.clearError();
    quickApproveAction.clearError();
  }, [bindingId, incidentId]);

  if (error && !data) {
    return (
      <ErrorNotice
        code={error}
        prefix="查询环境重启记录失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadList}>重试</button>}
      />
    );
  }
  if (!data) return <p className="ch-muted">正在查询环境重启记录…</p>;

  const resolvedItems = data.items.map(item => ({
    item,
    liveResponseStatus: findRestartLiveStatus(item.operation_id, responses),
    effectiveStatus: resolveRestartStatus(item, findRestartLiveStatus(item.operation_id, responses)),
  }));

  const hasPending = resolvedItems.some(({ effectiveStatus }) =>
    ["pending", "approved", "issued", "unknown"].includes(effectiveStatus),
  );
  const liveMutationBlocked = envDetail?.runtime?.can_mutate_from_live_source === false;
  const incidentBlockedReason = incident.status === "observing"
    ? "服务已进入恢复观察期，暂无需重启"
    : incident.status !== "investigating"
      ? "只有排查中的故障可在此发起重启"
      : undefined;

  const commonDisabledReason = incidentBlockedReason
    ?? (liveMutationBlocked ? "节点现场观测尚未核清，请等待重新采集后再发起重启" : undefined)
    ?? (hasPending ? "已有重启申请待处理，请先核对原操作" : undefined)
    ?? (selectableServices.length === 0 ? "当前环境暂无可重启的常驻服务" : undefined)
    ?? (selectedServices.length === 0 ? "请至少选择一个要重启的服务" : undefined);

  const canRequest = Boolean(data.can_request) && hub.can("maintenance.request", requestLockKey);
  const canApprove = Boolean(data.can_approve) && hub.can("maintenance.approve", quickApproveLockKey);

  const requestDisabledReason = commonDisabledReason
    ?? (!data.can_request ? "当前账号没有「申请环境维护」权限" : hub.whyCannot("maintenance.request", requestLockKey));
  const quickApproveDisabledReason = commonDisabledReason
    ?? (!data.can_approve ? "当前账号没有「审批环境维护」权限" : hub.whyCannot("maintenance.approve", quickApproveLockKey));

  const toggleService = (name: string) => {
    setSelectedServices(prev => prev.includes(name) ? prev.filter(s => s !== name) : [...prev, name]);
  };

  const findPending = (conflict: PendingCommand | null) =>
    conflict ? hub.pending.find(p => p.idempotency_key === conflict.idempotency_key) ?? null : null;
  const requestPending = findPending(requestAction.pendingConflict);
  const quickPending = findPending(quickApproveAction.pendingConflict);

  const buildRequestBody = () => ({
    expected_environment_revision: environmentRevision,
    services: selectedServices,
    incident_id: incidentId,
    ...(reason.trim() ? { reason: reason.trim() } : {}),
  });

  const submitRequest = async () => {
    if (!canRequest || requestDisabledReason || requesting) return;
    const outcome = await requestAction.run(baseRoute, buildRequestBody(), "POST", {
      lockKey: requestLockKey,
      actionKey: requestLockKey,
    });
    if (outcome.ok) {
      setReason("");
      reloadList();
      onChanged?.();
      const opId = outcome.receipt?.result?.operation_id;
      if (typeof opId === "string" && opId) {
        setSelectedOp(prev => ({ id: opId, index: prev.index + 1 }));
      }
    }
  };

  const submitQuickApprove = async () => {
    if (!canApprove || quickApproveDisabledReason || quickApproving) return;
    const outcome = await quickApproveAction.run(`${baseRoute}/quick-approve`, buildRequestBody(), "POST", {
      lockKey: quickApproveLockKey,
      actionKey: quickApproveLockKey,
    });
    if (outcome.ok) {
      setQuickApproveConfirmOpen(false);
      setReason("");
      reloadList();
      onChanged?.();
      const opId = outcome.receipt?.result?.operation_id;
      if (typeof opId === "string" && opId) {
        setSelectedOp(prev => ({ id: opId, index: prev.index + 1 }));
      }
    }
  };

  const latestResolved = resolvedItems[0] ?? null;
  const selectedEntry = selectedOp.id
    ? resolvedItems.find(entry => entry.item.operation_id === selectedOp.id) ?? null
    : null;

  return (
    <div className="ch-form-stack" id="incident-restarts">
      <section className="ch-card">
        <div className="ch-events-toolbar ch-row-wrap">
          <div className="ch-row ch-row-wrap">
            <h3 className="ch-section-title">按原镜像重启服务（环境维护）</h3>
            {latestResolved && (
              <StatusBadge
                value={latestResolved.effectiveStatus}
                label={RESTART_STATUS_LABELS[latestResolved.effectiveStatus]}
                domain="operation"
              />
            )}
          </div>
          <div className="ch-btn-group">
            {!restartsQuery && (
              <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={reloadList}>
                <IconRefresh size={12} />
                <span>{loading ? "刷新中…" : "刷新"}</span>
              </button>
            )}
            {data.can_request && (
              <ActionButton
                size="sm"
                disabled={!canRequest || !!requestDisabledReason || requesting}
                disabledReason={requestDisabledReason}
                onClick={() => { void submitRequest(); }}
              >
                {requesting ? "提交中…" : "申请重启所选服务"}
              </ActionButton>
            )}
            {data.can_approve && (
              <ActionButton
                size="sm"
                variant="danger"
                disabled={!canApprove || !!quickApproveDisabledReason || quickApproving}
                disabledReason={quickApproveDisabledReason}
                onClick={() => {
                  quickApproveAction.clearError();
                  setQuickApproveConfirmOpen(true);
                }}
              >
                {quickApproving ? "批准中…" : "批准并重启所选服务"}
              </ActionButton>
            )}
          </div>
        </div>

        <p className="ch-field-hint">
          按各服务当前实际运行的镜像和配置重启常驻服务，期间请求处理会短暂中断（一次性初始化服务不在此列）。重启成功不会自动关闭故障，系统会继续等待探测通过恢复窗口。
        </p>

        {refreshError && (
          <ErrorNotice
            tone="warn"
            code={refreshError}
            prefix="刷新重启记录失败"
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
                disabled={hub.isBusy(`retry:${requestPending.idempotency_key}`)}
                onClick={() => {
                  void hub.retry(requestPending).then(res => {
                    if (res.ok) { requestAction.clearError(); reloadList(); onChanged?.(); }
                    else if (res.error) { requestAction.setError(res.error); }
                  });
                }}
              >
                核对结果
              </ActionButton>
            ) : undefined}
          />
        )}
        {!quickApproveConfirmOpen && quickApproveAction.error && (
          <ErrorNotice
            code={quickApproveAction.error}
            prefix="批准重启失败"
            action={quickPending ? (
              <ActionButton
                type="button"
                size="sm"
                disabled={hub.isBusy(`retry:${quickPending.idempotency_key}`)}
                onClick={() => {
                  void hub.retry(quickPending).then(res => {
                    if (res.ok) { quickApproveAction.clearError(); reloadList(); onChanged?.(); }
                    else if (res.error) { quickApproveAction.setError(res.error); }
                  });
                }}
              >
                核对结果
              </ActionButton>
            ) : undefined}
          />
        )}

        {(data.can_request || data.can_approve) && selectableServices.length > 0 && (
          <div className="ch-stack-sm">
            <div className="ch-row ch-row-wrap">
              <span className="ch-field-label">选择常驻服务：</span>
              {selectableServices.map(name => {
                const rtSvc = envDetail?.runtime?.services?.[name];
                const obsSvc = envDetail?.observation?.state?.services?.[name];
                const state = rtSvc?.state ?? obsSvc?.state;
                return (
                  <label key={name} className="ch-check">
                    <input
                      type="checkbox"
                      checked={selectedServices.includes(name)}
                      disabled={requesting || quickApproving}
                      onChange={() => toggleService(name)}
                    />
                    <span className="ch-mono">{name}</span>
                    {state && (
                      <span className="ch-field-hint">({RESTART_SERVICE_STATE_LABELS[state] ?? state})</span>
                    )}
                    {affectedServices.includes(name) && <span className="ch-code-tag">受影响</span>}
                  </label>
                );
              })}
            </div>
            <label className="ch-field">
              <span className="ch-field-label">重启原因（可选）</span>
              <input
                className="ch-input"
                maxLength={512}
                disabled={requesting || quickApproving}
                value={reason}
                onChange={e => setReason(e.target.value)}
                placeholder="例如 重启异常进程并观察恢复"
              />
            </label>
          </div>
        )}

        {resolvedItems.length === 0 ? (
          <p className="ch-muted">当前故障暂无关联的重启记录</p>
        ) : (
          <div className="ch-stack-sm">
            {resolvedItems.map(({ item, effectiveStatus }) => (
              <div className="ch-events-toolbar ch-row-wrap" key={item.operation_id}>
                <IdChip value={item.operation_id} />
                <span className="ch-code-inline">{item.plan.services.join("、")}</span>
                {item.preauthorization_revision != null && (
                  <span className="ch-code-tag">预授权 r{item.preauthorization_revision}</span>
                )}
                <TimeText value={item.created_at} />
                <StatusBadge
                  value={effectiveStatus}
                  label={RESTART_STATUS_LABELS[effectiveStatus]}
                  domain="operation"
                />
                <ActionButton
                  size="sm"
                  onClick={() => setSelectedOp(prev => ({ id: item.operation_id, index: prev.index + 1 }))}
                >
                  {selectedOp.id === item.operation_id ? "刷新原操作" : "核对原操作"}
                </ActionButton>
              </div>
            ))}
          </div>
        )}
      </section>

      {selectedOp.id && (
        <RestartOperationCard
          key={selectedOp.id}
          hub={hub}
          nav={nav}
          baseRoute={baseRoute}
          bindingId={bindingId}
          operationId={selectedOp.id}
          environmentRevision={environmentRevision}
          canApprove={data.can_approve}
          reload={reload + selectedOp.index}
          incidentId={incidentId}
          listItem={selectedEntry?.item ?? null}
          liveResponseStatus={selectedEntry?.liveResponseStatus ?? null}
          onApproved={() => {
            reloadList();
            onChanged?.();
          }}
        />
      )}

      <ConfirmDialog
        open={quickApproveConfirmOpen}
        title={`确认批准重启「${incident.environment_id}」服务？`}
        confirmLabel={`确认重启（${selectedServices.length} 个服务）`}
        danger
        busy={quickApproving}
        description={
          <div className="ch-form-stack">
            <p className="ch-muted">
              即将按原镜像重启服务 <strong className="ch-mono">{selectedServices.join("、")}</strong>，重启期间对应服务会短暂中断。
            </p>
            <Callout tone="info">
              重启成功不会自动关闭关联故障，系统会继续等待健康探测连续通过恢复窗口后再确认业务恢复。
            </Callout>
            {quickApproveAction.error && <ErrorNotice code={quickApproveAction.error} prefix="批准重启失败" />}
          </div>
        }
        onCancel={() => {
          if (quickApproving) return;
          quickApproveAction.clearError();
          setQuickApproveConfirmOpen(false);
        }}
        onConfirm={() => { void submitQuickApprove(); }}
      />
    </div>
  );
}
