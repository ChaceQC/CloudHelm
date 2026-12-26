import { useEffect, useMemo, useState } from "react";
import { objectPath } from "../api";
import type { IncidentQueryResult } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import "../styles/ops-settings.css";
import type {
  EnvironmentView,
  PendingCommand,
  RestartListView,
  RestartOperationView,
  RestartStatus,
} from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const RESTART_STATES: Record<RestartStatus, string> = {
  pending: "待审批",
  approved: "已批准，等待节点执行",
  expired: "已过期",
  invalidated: "计划已失效",
  issued: "已发执行许可，等待节点上报",
  unknown: "结果待核对",
  succeeded: "服务重启成功",
  not_started: "未开始重启",
};

const SERVICE_STATE_LABELS: Record<string, string> = {
  running: "运行中",
  stopped: "已停止",
  completed: "已完成",
};

export interface EnvironmentRestartsPanelProps {
  hub: Hub;
  nav: AppNavigation;
  projectId: string;
  bindingId: string;
  envName?: string;
  environmentRevision: number;
  envDetail?: EnvironmentView | null;
  /** 可选：当在故障详情内复用时传入，用于按故障过滤及关联重启记录。 */
  incidentId?: string | null;
  incidentStatus?: string | null;
  /** 可选：调用方提供的可选服务列表（不传时从 envDetail.runtime / observation 推导已部署常驻服务）。 */
  services?: string[];
  affectedServices?: string[];
  /** 可选：父组件已拉取时透传，避免重复请求。 */
  restartsQuery?: IncidentQueryResult<RestartListView>;
  reload?: number;
  id?: string;
  onChanged?: () => void;
}

export function EnvironmentRestartsPanel({
  hub,
  nav,
  projectId,
  bindingId,
  envName,
  environmentRevision,
  envDetail,
  incidentId = null,
  incidentStatus = null,
  services,
  affectedServices = [],
  restartsQuery,
  reload = 0,
  id,
  onChanged,
}: EnvironmentRestartsPanelProps) {
  const baseRoute = `${objectPath(projectId, "environments", bindingId)}/restarts`;
  const listRoute = incidentId
    ? `${baseRoute}?incident_id=${encodeURIComponent(incidentId)}`
    : baseRoute;
  const envRev = (hub.domainRevs.environmentById[bindingId] ?? 0) + hub.domainRevs.environments;

  const internalQuery = useScopedQuery<RestartListView>({
    hub,
    route: listRoute,
    enabled: restartsQuery === undefined && Boolean(projectId && bindingId),
    resetKey: `${hub.generation ?? ""}\0${listRoute}`,
    deps: [envRev, reload],
  });

  const data = restartsQuery ? restartsQuery.data : internalQuery.data;
  const error = restartsQuery ? restartsQuery.error : internalQuery.error;
  const refreshError = restartsQuery ? restartsQuery.refreshError : internalQuery.refreshError;
  const reloadList = restartsQuery ? restartsQuery.reload : internalQuery.reload;
  const loading = restartsQuery ? false : (internalQuery.loading || internalQuery.refreshing);

  // 仅列出已部署的常驻服务（排除一次性 init/completed 与 missing 容器）。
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
    if (services && services.length > 0) return services;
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

  const scopeKey = incidentId ? `incident:${incidentId}` : `env:${bindingId}`;
  const requestLockKey = `${scopeKey}:request-restart`;
  const quickApproveLockKey = `${scopeKey}:quick-approve-restart`;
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

  const hasPending = data.items.some(item => ["pending", "approved", "issued", "unknown"].includes(item.status));
  const liveMutationBlocked = envDetail?.runtime?.can_mutate_from_live_source === false;
  const incidentBlockedReason = incidentId && incidentStatus
    ? (incidentStatus === "observing"
        ? "服务已进入恢复观察期，暂无需重启"
        : incidentStatus !== "investigating"
          ? "只有排查中的故障可在此发起重启"
          : undefined)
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
    ...(incidentId ? { incident_id: incidentId } : {}),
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

  return (
    <div className="ch-form-stack" id={id}>
      <section className="ch-card">
        <div className="ch-events-toolbar" style={{ flexWrap: "wrap" }}>
          <h3 className="ch-section-title">
            {incidentId ? "按原镜像重启服务（环境维护）" : `服务重启${envName ? ` · ${envName}` : ""}`}
          </h3>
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

        <p className="ch-muted" style={{ margin: 0, fontSize: 12 }}>
          按各服务当前实际运行的镜像和配置重启常驻服务，期间请求处理会短暂中断（一次性初始化服务不在此列）。
          {incidentId ? " 重启成功不会自动关闭故障，系统会继续等待探测通过恢复窗口。" : " 没有线上故障时也可以直接发起日常重启。"}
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
                    if (res.ok) {
                      requestAction.clearError();
                      reloadList();
                      onChanged?.();
                    } else if (res.error) {
                      requestAction.setError(res.error);
                    }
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
                    if (res.ok) {
                      quickApproveAction.clearError();
                      reloadList();
                      onChanged?.();
                    } else if (res.error) {
                      quickApproveAction.setError(res.error);
                    }
                  });
                }}
              >
                核对结果
              </ActionButton>
            ) : undefined}
          />
        )}

        {(data.can_request || data.can_approve) && selectableServices.length > 0 && (
          <div className="ch-form-stack" style={{ gap: 8 }}>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 12, alignItems: "center" }}>
              <span className="ch-field-label" style={{ margin: 0 }}>选择常驻服务：</span>
              {selectableServices.map(name => {
                const rtSvc = envDetail?.runtime?.services?.[name];
                const obsSvc = envDetail?.observation?.state?.services?.[name];
                const state = rtSvc?.state ?? obsSvc?.state;
                return (
                  <label key={name} className="ch-check" style={{ fontSize: 13 }}>
                    <input
                      type="checkbox"
                      checked={selectedServices.includes(name)}
                      disabled={requesting || quickApproving}
                      onChange={() => toggleService(name)}
                    />
                    <span className="ch-mono">{name}</span>
                    {state && (
                      <span className="ch-muted" style={{ fontSize: 11 }}>
                        ({SERVICE_STATE_LABELS[state] ?? state})
                      </span>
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
                placeholder={incidentId ? "例如 重启异常进程并观察恢复" : "例如 释放内存或重载工作进程"}
              />
            </label>
          </div>
        )}

        {!data.items.length ? (
          <p className="ch-muted" style={{ margin: 0 }}>
            {incidentId ? "当前故障暂无关联的重启记录" : "当前环境暂无重启记录"}
          </p>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {data.items.map(item => (
              <div className="ch-events-toolbar" key={item.operation_id} style={{ flexWrap: "wrap" }}>
                <IdChip value={item.operation_id} />
                <span className="ch-code-inline">{item.plan.services.join("、")}</span>
                {item.preauthorization_revision != null && (
                  <span className="ch-code-tag">预授权 r{item.preauthorization_revision}</span>
                )}
                {item.incident_id && !incidentId && (
                  <IdChip value={item.incident_id} label="关联故障" onClick={() => nav.openIncident(item.incident_id!)} />
                )}
                <TimeText value={item.created_at} />
                <StatusBadge value={item.status} label={RESTART_STATES[item.status]} domain="incident" />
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
        <RestartOperationDetailCard
          key={selectedOp.id}
          hub={hub}
          nav={nav}
          baseRoute={baseRoute}
          operationId={selectedOp.id}
          environmentRevision={environmentRevision}
          canApprove={data.can_approve}
          reload={reload + selectedOp.index}
          incidentId={incidentId}
          onApproved={() => {
            reloadList();
            onChanged?.();
          }}
        />
      )}

      <ConfirmDialog
        open={quickApproveConfirmOpen}
        title={`确认批准重启${envName ? `「${envName}」` : ""}服务？`}
        confirmLabel={`确认重启（${selectedServices.length} 个服务）`}
        danger
        busy={quickApproving}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              即将按原镜像重启服务 <strong className="ch-mono">{selectedServices.join("、")}</strong>，重启期间对应服务会短暂中断。
            </p>
            {incidentId && (
              <Callout tone="info">
                重启成功不会自动关闭关联故障，系统会继续等待健康探测连续通过恢复窗口后再确认业务恢复。
              </Callout>
            )}
            {quickApproveAction.error && (
              <ErrorNotice code={quickApproveAction.error} prefix="批准重启失败" />
            )}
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

function RestartOperationDetailCard({
  hub,
  nav,
  baseRoute,
  operationId,
  environmentRevision,
  canApprove,
  reload,
  incidentId,
  onApproved,
}: {
  hub: Hub;
  nav: AppNavigation;
  baseRoute: string;
  operationId: string;
  environmentRevision: number;
  canApprove: boolean;
  reload: number;
  incidentId?: string | null;
  onApproved: () => void;
}) {
  const path = `${baseRoute}/${encodeURIComponent(operationId)}`;
  const query = useScopedQuery<RestartOperationView>({
    hub,
    route: path,
    resetKey: `${hub.generation ?? ""}\0${path}`,
    deps: [reload],
  });
  const [confirmOpen, setConfirmOpen] = useState(false);
  const approveAction = useCommandAction(hub);
  const approveLockKey = `restart:${operationId}:approve`;
  const approving = approveAction.isRunning(approveLockKey);

  if (query.error && !query.data) {
    return (
      <ErrorNotice
        code={query.error}
        prefix="查询原重启操作失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={query.reload}>重试</button>}
      />
    );
  }
  if (!query.data) return <p className="ch-muted">正在核对重启计划与节点上报结果…</p>;

  const data = query.data;
  const { plan, result, status, approved_by, approved_at, requested_by, created_at } = data;
  const revChanged = environmentRevision !== plan.environment_revision;
  const approveDisabledReason = revChanged
    ? `环境修订已由 r${plan.environment_revision} 变为 r${environmentRevision}，请刷新后重新核对`
    : !canApprove
      ? "当前账号没有「审批环境维护」权限"
      : hub.whyCannot("maintenance.approve", approveLockKey);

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
      query.reload();
      onApproved();
    } else if (outcome.error) {
      approveAction.setError(outcome.error);
    }
  };

  return (
    <section className="ch-card">
      <div className="ch-events-toolbar" style={{ flexWrap: "wrap" }}>
        <h3 className="ch-section-title">重启计划 <IdChip value={operationId} /></h3>
        <div className="ch-btn-group">
          {data.preauthorization_revision != null && (
            <span className="ch-code-tag">预授权 r{data.preauthorization_revision}</span>
          )}
          <StatusBadge value={status} label={RESTART_STATES[status]} domain="incident" />
        </div>
      </div>

      {query.refreshError && (
        <ErrorNotice
          tone="warn"
          code={query.refreshError}
          prefix="刷新重启计划失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={query.reload}>重试</button>}
        />
      )}

      <Callout tone={status === "pending" ? "warn" : "neutral"} title="重启影响">
        <div>{plan.impact}</div>
        {(incidentId || data.incident_id) && (
          <div className="ch-muted" style={{ marginTop: 4, fontSize: 12 }}>
            重启成功不会自动关闭关联故障，需等待探测持续通过恢复窗口。
          </div>
        )}
      </Callout>

      <KeyValueGrid items={[
        { label: "申请人", value: requested_by },
        { label: "申请时间", value: <TimeText value={created_at} /> },
        ...(data.reason ? [{ label: "重启原因", value: data.reason }] : []),
        { label: "计划有效期至", value: <TimeText value={plan.expires_at} mode={status === "pending" ? "countdown" : "auto"} /> },
        { label: "目标环境", value: <>{plan.binding.environment_id} · r{plan.environment_revision}</> },
        { label: "目标机", value: <IdChip value={plan.binding.target_id} /> },
        { label: "目标服务", value: <span className="ch-mono">{plan.services.join("、")}</span> },
        {
          label: "整体版本",
          value: plan.release_id
            ? <IdChip value={plan.release_id} onClick={() => nav.openRelease(plan.release_id!)} />
            : <span className="ch-muted">混合版本（见下表各服务来源）</span>,
        },
        {
          label: "整体配置修订",
          value: plan.config_revision_id
            ? <IdChip value={plan.config_revision_id} onClick={() => nav.openObject(plan.config_revision_id!)} />
            : <span className="ch-muted">按各服务原配置</span>,
        },
        { label: "数据库修订", value: plan.database_revision ?? "无数据库" },
        ...(plan.deployment_id ? [{
          label: "来源部署",
          value: <IdChip value={plan.deployment_id} onClick={() =>
            nav.openOperation({ kind: "deployment", operationId: plan.deployment_id!, autoQuery: true })} />,
        }] : []),
        ...(data.incident_id ? [{
          label: "关联故障",
          value: <IdChip value={data.incident_id} onClick={() => nav.openIncident(data.incident_id!)} />,
        }] : []),
        { label: "现场观测", value: <IdChip value={plan.observation_id} /> },
        { label: "计划摘要", value: <IdChip value={data.plan_digest} /> },
      ]} />

      <div className="ch-table-wrap">
        <table className="ch-table">
          <thead>
            <tr>
              <th>服务</th>
              <th>申请时状态</th>
              <th>服务来源 Release / 配置</th>
              <th>来源操作</th>
              <th>计划镜像</th>
              {result && <th>节点核对镜像</th>}
            </tr>
          </thead>
          <tbody>
            {plan.services.map(svc => {
              const source = plan.service_sources?.[svc];
              return (
                <tr key={svc}>
                  <td className="ch-mono" style={{ fontWeight: 600 }}>{svc}</td>
                  <td>{SERVICE_STATE_LABELS[plan.service_states[svc]] ?? plan.service_states[svc]}</td>
                  <td>
                    {source ? (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                        {source.release_id && (
                          <IdChip value={source.release_id} onClick={() => nav.openRelease(source.release_id!)} />
                        )}
                        {source.config_revision_id && (
                          <IdChip value={source.config_revision_id} onClick={() => nav.openObject(source.config_revision_id!)} />
                        )}
                        {!source.release_id && !source.config_revision_id && <span className="ch-muted">—</span>}
                      </div>
                    ) : (
                      <span className="ch-muted">—</span>
                    )}
                  </td>
                  <td>
                    {source?.operation_id ? (
                      <IdChip
                        value={source.operation_id}
                        onClick={() => nav.openOperation({ kind: "deployment", operationId: source.operation_id, autoQuery: true })}
                      />
                    ) : <span className="ch-muted">—</span>}
                  </td>
                  <td><IdChip value={plan.loaded_image_ids[svc]} /></td>
                  {result && <td><IdChip value={result.loaded_image_ids?.[svc]} /></td>}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {status === "pending" && canApprove && (
        <div className="ch-btn-group">
          <ActionButton
            variant="danger"
            disabled={!!approveDisabledReason || approving}
            disabledReason={approveDisabledReason}
            onClick={() => {
              approveAction.clearError();
              setConfirmOpen(true);
            }}
          >
            {approving ? "批准中…" : "批准按原镜像重启"}
          </ActionButton>
          {approveDisabledReason && <span className="ch-muted">{approveDisabledReason}</span>}
        </div>
      )}
      {approved_by && (
        <div style={{ fontSize: 13 }}>
          {approved_by} 已批准 · <TimeText value={approved_at} />
          {data.preauthorization_revision != null && `（环境预授权 r${data.preauthorization_revision}）`}
        </div>
      )}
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
            {(incidentId || data.incident_id) && (
              <p className="ch-muted" style={{ margin: 0 }}>
                重启成功不会自动关闭关联故障，仍需等待健康探测持续通过恢复窗口。
              </p>
            )}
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
              `${path}/approve`,
              { plan_digest: data.plan_digest },
              "POST",
              { lockKey: approveLockKey, actionKey: approveLockKey },
            );
            if (outcome.ok) {
              setConfirmOpen(false);
              query.reload();
              onApproved();
            }
          })();
        }}
      />
    </section>
  );
}
