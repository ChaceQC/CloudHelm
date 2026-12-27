import { useState } from "react";
import type { AppNavigation } from "../../lib/navigation";
import { useCommandAction } from "../../lib/useCommandAction";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type { PendingCommand, RestartOperationView } from "../../types";
import type { Hub } from "../../useHub";
import { ConfirmDialog } from "../ConfirmDialog";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "../Primitives";
import {
  resolveRestartStatus,
  RESTART_SERVICE_STATE_LABELS,
  RESTART_STATUS_LABELS,
} from "./restartStatus";

export function RestartOperationCard({
  hub,
  nav,
  baseRoute,
  bindingId,
  operationId,
  environmentRevision,
  canApprove,
  reload,
  incidentId,
  listItem,
  liveResponseStatus,
  onApproved,
}: {
  hub: Hub;
  nav: AppNavigation;
  baseRoute: string;
  bindingId: string;
  operationId: string;
  environmentRevision: number;
  canApprove: boolean;
  reload: number;
  incidentId?: string | null;
  listItem?: RestartOperationView | null;
  liveResponseStatus?: string | null;
  onApproved: () => void;
}) {
  const path = `${baseRoute}/${encodeURIComponent(operationId)}`;
  const envRev = (hub.domainRevs.environmentById[bindingId] ?? 0) + hub.domainRevs.environments;
  const query = useScopedQuery<RestartOperationView>({
    hub,
    route: path,
    resetKey: `${hub.generation ?? ""}\0${path}`,
    deps: [
      reload,
      hub.domainRevs.incidents,
      envRev,
      listItem?.revision ?? 0,
      listItem?.status ?? "",
      liveResponseStatus ?? "",
    ],
  });
  const [confirmOpen, setConfirmOpen] = useState(false);
  const approveAction = useCommandAction(hub);
  const approveLockKey = `restart:${operationId}:approve`;
  const approving = approveAction.isRunning(approveLockKey);

  if (query.error && !query.data && !listItem) {
    return (
      <ErrorNotice
        code={query.error}
        prefix="查询原重启操作失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={query.reload}>重试</button>}
      />
    );
  }
  const fetched = query.data;
  const data = fetched && listItem
    ? (listItem.revision > fetched.revision ? listItem : fetched)
    : (fetched ?? listItem);
  if (!data) return <p className="ch-muted">正在核对重启计划与节点上报结果…</p>;

  const effectiveStatus = resolveRestartStatus(
    {
      status: listItem && resolveRestartStatus(listItem) === "succeeded" ? "succeeded" : data.status,
      result: data.result ?? listItem?.result ?? null,
    },
    liveResponseStatus,
  );
  const { plan, result, approved_by, approved_at, requested_by, created_at } = data;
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
      <div className="ch-events-toolbar ch-row-wrap">
        <h3 className="ch-section-title">重启计划 <IdChip value={operationId} /></h3>
        <div className="ch-btn-group">
          {data.preauthorization_revision != null && (
            <span className="ch-code-tag">预授权 r{data.preauthorization_revision}</span>
          )}
          <StatusBadge
            value={effectiveStatus}
            label={RESTART_STATUS_LABELS[effectiveStatus]}
            domain="operation"
          />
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

      <Callout tone={effectiveStatus === "pending" ? "warn" : effectiveStatus === "succeeded" ? "success" : "neutral"} title="重启影响">
        <div>{plan.impact}</div>
        {(incidentId || data.incident_id) && (
          <div className="ch-field-hint ch-mt-xs">
            重启成功不会自动关闭关联故障，需等待探测持续通过恢复窗口。
          </div>
        )}
      </Callout>

      <KeyValueGrid items={[
        { label: "申请人", value: requested_by },
        { label: "申请时间", value: <TimeText value={created_at} /> },
        ...(data.reason ? [{ label: "重启原因", value: data.reason }] : []),
        { label: "计划有效期至", value: <TimeText value={plan.expires_at} mode={effectiveStatus === "pending" ? "countdown" : "auto"} /> },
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
                  <td className="ch-mono"><strong>{svc}</strong></td>
                  <td>{RESTART_SERVICE_STATE_LABELS[plan.service_states[svc]] ?? plan.service_states[svc]}</td>
                  <td>
                    {source ? (
                      <div className="ch-row ch-row-wrap">
                        {source.release_id && (
                          <IdChip value={source.release_id} onClick={() => nav.openRelease(source.release_id!)} />
                        )}
                        {source.config_revision_id && (
                          <IdChip value={source.config_revision_id} onClick={() => nav.openObject(source.config_revision_id!)} />
                        )}
                        {!source.release_id && !source.config_revision_id && <span className="ch-muted">—</span>}
                      </div>
                    ) : <span className="ch-muted">—</span>}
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

      {effectiveStatus === "pending" && canApprove && (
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
        <div className="ch-row ch-row-wrap">
          <span>
            {approved_by} 已批准 · <TimeText value={approved_at} />
            {data.preauthorization_revision != null && `（环境预授权 r${data.preauthorization_revision}）`}
          </span>
          {effectiveStatus === "succeeded" && (
            <StatusBadge value="succeeded" label="已执行完成" domain="operation" />
          )}
        </div>
      )}

      {effectiveStatus === "unknown" && (
        <Callout tone="warn">原操作结果尚未核清，请等待目标机上报，勿重复重启。</Callout>
      )}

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
          <div className="ch-stack-sm">
            <p className="ch-muted">
              即将批准按原镜像重启服务 <strong className="ch-mono">{plan.services.join("、")}</strong>，重启期间对应服务会短暂中断。
            </p>
            <p className="ch-muted">重启影响：{plan.impact}</p>
            {(incidentId || data.incident_id) && (
              <p className="ch-muted">重启成功不会自动关闭关联故障，仍需等待健康探测持续通过恢复窗口。</p>
            )}
            {approveAction.error && (
              <ErrorNotice
                code={approveAction.error}
                prefix="批准重启失败"
                action={approvePending ? (
                  <ActionButton type="button" size="sm" disabled={retryingApprove} onClick={() => { void handleRetryApprove(); }}>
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
