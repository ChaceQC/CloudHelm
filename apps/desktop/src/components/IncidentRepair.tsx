import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, HubError, sessionChanged } from "../api";
import { type IncidentQueryResult, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import { INCIDENT_RESPONSE_ORIGIN_LABELS } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import type {
  IncidentLiveSourceView,
  IncidentRepairListView,
  IncidentRepairProgressView,
  IncidentRepairView,
  IncidentView,
  PendingCommand,
  RepairProgressItemView,
  RepairSourceView,
} from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export type Progress = IncidentRepairProgressView;

const serviceStateLabels: Record<string, string> = {
  running: "运行中",
  stopped: "已停止",
  completed: "已完成",
};

export function defaultRepairCriteria(incident: IncidentView): string {
  return `修复线上故障：${incident.impact}，确保探测与全部正式验收项恢复通过。`.slice(0, 2048);
}

function normalizeProgressItems(progress: IncidentRepairProgressView): RepairProgressItemView[] {
  if (progress.items && progress.items.length > 0) return progress.items;
  if (!progress.repair_task_id) return [];
  return [{
    response_id: "latest",
    origin: "manual",
    repair_task_id: progress.repair_task_id,
    repair_state: progress.repair_state,
    maintenance_branch: progress.maintenance_branch ?? null,
    delivery_id: null,
    integrated_commit: progress.integrated_commit,
    deployed_release_id: progress.deployed_release_id,
    deployment_id: progress.deployment_id,
    deployed_at: progress.deployed_at,
    backmerge_task_id: progress.backmerge_task_id,
    backmerge_state: progress.backmerge_state,
    backmerge_queue_state: progress.backmerge_queue_state,
    created_at: null,
  }];
}

export function RepairProgress({ progress, nav }: { progress: Progress; nav: AppNavigation }) {
  const items = normalizeProgressItems(progress);
  if (items.length === 0) return null;

  return (
    <section className="ch-card">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">修复与回合并进度（{items.length} 条）</h3>
        <StatusBadge value={progress.status} domain="incident" />
        {progress.resolved_at && <TimeText value={progress.resolved_at} />}
      </div>
      <div className="ch-form-stack">
        {items.map((item, idx) => (
          <div className="ch-card-subtle ch-form-stack" key={`${item.response_id}:${item.repair_task_id}`}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong>修复 #{items.length - idx}</strong>
              <span className="ch-code-tag">{INCIDENT_RESPONSE_ORIGIN_LABELS[item.origin] ?? item.origin}</span>
              <IdChip value={item.repair_task_id} onClick={() => nav.openTask(item.repair_task_id)} />
              {item.repair_state && <StatusBadge value={item.repair_state} domain="task" />}
              {item.response_id !== "latest" && <IdChip label="处置" value={item.response_id} />}
              {item.created_at && (
                <span className="ch-muted" style={{ marginLeft: "auto", fontSize: 12 }}>
                  <TimeText value={item.created_at} />
                </span>
              )}
            </div>
            <KeyValueGrid items={[
              ...(item.maintenance_branch ? [{ label: "维护分支", value: <IdChip value={item.maintenance_branch} /> }] : []),
              { label: "维护分支合入提交", value: item.integrated_commit ? <IdChip value={item.integrated_commit} /> : "尚未合入" },
              {
                label: "修复上线版本",
                value: item.deployed_release_id ? (
                  <>
                    <IdChip value={item.deployed_release_id} onClick={() => nav.openRelease(item.deployed_release_id!)} />
                    {" "}
                    <TimeText value={item.deployed_at} />
                  </>
                ) : "暂无已验证的部署",
              },
              ...(item.deployment_id ? [{
                label: "关联部署",
                value: (
                  <IdChip
                    value={item.deployment_id}
                    onClick={() => nav.openOperation({ kind: "deployment", operationId: item.deployment_id!, autoQuery: true })}
                  />
                ),
              }] : []),
              ...(item.delivery_id ? [{
          label: "关联交付单",
          value: <IdChip value={item.delivery_id} onClick={() => nav.openDelivery(item.delivery_id!)} />,
        }] : []),
              {
                label: "回合并主分支",
                value: item.backmerge_task_id ? (
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <IdChip value={item.backmerge_task_id} onClick={() => nav.openTask(item.backmerge_task_id!)} />
                    {item.backmerge_state && <StatusBadge value={item.backmerge_state} domain="task" />}
                    {item.backmerge_queue_state ? (
                      <ActionButton size="sm" onClick={() => nav.openMergeQueue(undefined, item.backmerge_task_id!)}>
                        合并队列 <StatusBadge value={item.backmerge_queue_state} domain="review" />
                      </ActionButton>
                    ) : <span className="ch-muted">尚未入队</span>}
                  </div>
                ) : "尚未创建回合并任务",
              },
            ]} />
          </div>
        ))}
      </div>
    </section>
  );
}

export function IncidentRepair({
  hub,
  nav,
  incident,
  route,
  reload,
  canRequest,
  canQuickStart = false,
  releaseMissing = false,
  availableServices = [],
  currentRuntime = null,
  repairsQuery,
  onChanged,
}: {
  hub: Hub;
  nav: AppNavigation;
  incident: IncidentView;
  route: string;
  reload: number;
  canRequest: boolean;
  /** 具备一键发起并启动修复任务的完整权限时为 true，与顶部快捷按钮保持一致。 */
  canQuickStart?: boolean;
  releaseMissing?: boolean;
  availableServices?: string[];
  currentRuntime?: IncidentLiveSourceView | null;
  repairsQuery?: IncidentQueryResult<IncidentRepairListView>;
  onChanged?: () => void;
}) {
  const fallback = useIncidentQuery<IncidentRepairListView>(
    hub,
    route + "/repairs",
    reload,
    repairsQuery === undefined,
  );
  const query = repairsQuery ?? fallback;
  const { data, error, refreshError, reload: reloadRepairs } = query;

  const isMixedVersion = currentRuntime?.version_status === "mixed";

  const serviceCandidates = useMemo(() => {
    const byName = new Map<string, { service: string; releaseId: string | null; status: string | null }>();
    for (const svc of currentRuntime?.services ?? []) {
      byName.set(svc.service, {
        service: svc.service,
        releaseId: svc.origin_release_id ?? null,
        status: svc.status ?? null,
      });
    }
    for (const name of [...availableServices, ...(incident.affected_services ?? [])]) {
      if (!byName.has(name)) {
        byName.set(name, { service: name, releaseId: null, status: null });
      }
    }
    return Array.from(byName.values());
  }, [currentRuntime?.services, availableServices, incident.affected_services]);

  const [targetServices, setTargetServices] = useState<string[]>([]);
  const [source, setSource] = useState<RepairSourceView>();
  const [checking, setChecking] = useState(false);
  const [failure, setFailure] = useState<{ code: string; ids: string[] }>();
  const [criteria, setCriteria] = useState("");
  const mountedRef = useRef(true);
  const createAction = useCommandAction(hub);
  const createLockKey = `incident:${incident.incident_id}:create-repair`;
  const creating = createAction.isRunning(createLockKey);

  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => {
    setSource(undefined);
    setFailure(undefined);
    setCriteria("");
    if (isMixedVersion) {
      const affected = (incident.affected_services ?? []).filter(s => serviceCandidates.some(c => c.service === s));
      setTargetServices(affected);
    } else {
      setTargetServices([]);
    }
    createAction.clearError();
  }, [incident.incident_id, isMixedVersion]);

  const toggleTargetService = (name: string) => {
    setSource(undefined);
    setFailure(undefined);
    setTargetServices(prev => (prev.includes(name) ? prev.filter(item => item !== name) : [...prev, name]));
  };

  const checkSource = async () => {
    setChecking(true);
    setFailure(undefined);
    try {
      const qs = targetServices.length > 0
        ? "?" + targetServices.map(s => `services=${encodeURIComponent(s)}`).join("&")
        : "";
      const next = await hub.query<RepairSourceView>(route + "/repair-source" + qs, () => mountedRef.current);
      if (mountedRef.current) setSource(next);
    } catch (reason) {
      if (mountedRef.current && !sessionChanged(reason)) {
        setFailure({ code: codeOf(reason), ids: reason instanceof HubError ? reason.blockingObjects : [] });
      }
    } finally {
      if (mountedRef.current) setChecking(false);
    }
  };

  if (error && !data) {
    return (
      <ErrorNotice
        code={error}
        prefix="查询修复任务列表失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadRepairs}>重试</button>}
      />
    );
  }
  if (!data) return <p className="ch-muted">正在查询修复任务…</p>;

  const repairs = data.items;
  const active = incident.status === "investigating" || incident.status === "observing";
  const hasPermission = canQuickStart || (canRequest && hub.can("incident.request", createLockKey));
  const mixedSelectionMissing = isMixedVersion && targetServices.length === 0;
  const createDisabledReason = (
    !active
      ? "只有排查中或观察中的故障可发起修复"
      : releaseMissing && !isMixedVersion
        ? "未关联线上版本"
        : !hasPermission
          ? (hub.whyCannot("incident.request", createLockKey) ?? "当前账号没有发起修复的权限")
          : mixedSelectionMissing
            ? "当前环境处于混合版本，请先勾选属于同一发布版本的目标服务"
            : !canQuickStart && !source
              ? "请先点击「核对线上版本」确认源码与镜像"
              : hub.whyCannot(undefined, createLockKey)
  );

  const activePending: PendingCommand | null = createAction.pendingConflict
    ? hub.pending.find(p => p.idempotency_key === createAction.pendingConflict?.idempotency_key) ?? null
    : null;
  const retryingPending = Boolean(activePending && hub.isBusy(`retry:${activePending.idempotency_key}`));

  const handleRetryPending = async () => {
    if (!activePending) return;
    const outcome = await hub.retry(activePending);
    if (outcome.ok) {
      createAction.clearError();
      setCriteria("");
      reloadRepairs();
      onChanged?.();
      void hub.refreshInbox();
    } else if (outcome.error) {
      createAction.setError(outcome.error);
    }
  };

  return (
    <section className="ch-card ch-form-stack" id="incident-repair">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">
          代码修复{repairs.length > 0 ? `（已发起 ${repairs.length} 次）` : ""}
        </h3>
        {active && (
          <ActionButton
            size="sm"
            disabled={checking || (releaseMissing && !isMixedVersion) || mixedSelectionMissing}
            disabledReason={
              mixedSelectionMissing
                ? "请先勾选要核对的目标服务"
                : releaseMissing && !isMixedVersion
                  ? "未关联线上版本"
                  : undefined
            }
            onClick={() => { void checkSource(); }}
          >
            {checking ? "核对中…" : source ? "重新核对线上版本" : "核对线上版本"}
          </ActionButton>
        )}
      </div>

      {refreshError && (
        <ErrorNotice
          tone="warn"
          code={refreshError}
          prefix="刷新修复任务列表失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadRepairs}>重试</button>}
        />
      )}

      {repairs.length > 0 && (
        <div className="ch-form-stack">
          {repairs.map((item, idx) => (
            <RepairRecordCard
              key={item.response_id ?? `${item.task_id}-${idx}`}
              item={item}
              index={repairs.length - idx}
              nav={nav}
            />
          ))}
        </div>
      )}

      {active && (canRequest || canQuickStart) ? (
        <div className="ch-card-subtle ch-form-stack">
          <h4 className="ch-section-title">
            {repairs.length > 0 ? "发起补充修复任务" : "从线上版本创建修复任务"}
          </h4>
          <p className="ch-muted" style={{ margin: 0 }}>
            {canQuickStart
              ? "可直接基于当前线上版本创建并启动修复任务，也可先点「核对线上版本」确认提交、镜像与目标服务。"
              : "请先核对目标机上的服务和源码版本，Hub 会从已核实的提交新建维护分支。"}
          </p>

          {isMixedVersion && (
            <Callout tone="warn" title="当前环境处于混合版本状态">
              请勾选同一发布版本下需要修复的服务，再核对线上版本并提交修复；如需修复其他版本服务，可分别发起多次修复。
            </Callout>
          )}

          {serviceCandidates.length > 0 && (
            isMixedVersion ? (
              <div className="ch-field">
                <span className="ch-field-label">选择本次修复的目标服务（必填）</span>
                <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  {serviceCandidates.map(svc => (
                    <label key={svc.service} className="ch-check" style={{ fontSize: 13 }}>
                      <input
                        type="checkbox"
                        checked={targetServices.includes(svc.service)}
                        disabled={creating || checking}
                        onChange={() => toggleTargetService(svc.service)}
                      />
                      <span className="ch-mono">{svc.service}</span>
                      {incident.affected_services?.includes(svc.service) && <span className="ch-code-tag">受影响</span>}
                      {svc.releaseId && <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>版本 {svc.releaseId}</span>}
                      {svc.status === "unverified" && <StatusBadge value="unverified" />}
                    </label>
                  ))}
                </div>
              </div>
            ) : (
              <details className="ch-disclosure">
                <summary>
                  <span>
                    指定目标服务（可选{targetServices.length > 0 ? `，已选 ${targetServices.length} 个` : "，默认按全部已确认服务"}）
                  </span>
                  <IconChevronDown size={13} />
                </summary>
                <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                  {serviceCandidates.map(svc => (
                    <label key={svc.service} className="ch-check" style={{ fontSize: 13 }}>
                      <input
                        type="checkbox"
                        checked={targetServices.includes(svc.service)}
                        disabled={creating || checking}
                        onChange={() => toggleTargetService(svc.service)}
                      />
                      <span className="ch-mono">{svc.service}</span>
                      {incident.affected_services?.includes(svc.service) && <span className="ch-code-tag">受影响</span>}
                      {svc.releaseId && <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>版本 {svc.releaseId}</span>}
                    </label>
                  ))}
                </div>
              </details>
            )
          )}

          {failure && (
            <ErrorNotice
              code={failure.code}
              prefix="无法确认线上版本"
              action={failure.ids.map(id => <IdChip key={id} value={id} />)}
            />
          )}
          {source && <SourceSummary source={source} nav={nav} />}

          <form
            className="ch-form-stack"
            onSubmit={event => {
              event.preventDefault();
              if (creating || createDisabledReason) return;
              void (async () => {
                const trimmed = criteria.trim();
                const targetPayload = targetServices.length > 0 ? { target_services: targetServices } : {};
                const outcome = canQuickStart
                  ? await createAction.run(
                      route + "/repair/quick-start",
                      {
                        ...(source ? { observation_id: source.observation_id } : {}),
                        ...(trimmed ? { acceptance_criteria: trimmed } : {}),
                        ...targetPayload,
                      },
                      "POST",
                      { lockKey: createLockKey },
                    )
                  : await createAction.run(
                      route + "/repair",
                      {
                        observation_id: source!.observation_id,
                        acceptance_criteria: trimmed || defaultRepairCriteria(incident),
                        ...targetPayload,
                      },
                      "POST",
                      { lockKey: createLockKey },
                    );
                if (outcome.ok) {
                  setCriteria("");
                  setSource(undefined);
                  reloadRepairs();
                  onChanged?.();
                  void hub.refreshInbox();
                  const taskId = outcome.receipt?.result?.task_id;
                  if (canQuickStart && typeof taskId === "string" && taskId) {
                    nav.openTask(taskId);
                  }
                }
              })();
            }}
          >
            <label className="ch-field">
              <span className="ch-field-label">补充验收要求（可选）</span>
              <textarea
                className="ch-textarea"
                name="criteria"
                rows={3}
                maxLength={2048}
                disabled={creating}
                placeholder="留空则按故障现场和诊断结果自动生成"
                value={criteria}
                onChange={e => setCriteria(e.target.value)}
              />
              <span className="ch-field-hint">说明如何复现并验证修复，留空将按故障影响自动生成验收要求。</span>
            </label>
            {createAction.error && (
              <ErrorNotice
                code={createAction.error}
                prefix="创建修复任务失败"
                action={activePending ? (
                  <ActionButton
                    type="button"
                    size="sm"
                    disabled={retryingPending}
                    onClick={() => { void handleRetryPending(); }}
                  >
                    {retryingPending ? "核对中…" : "核对结果"}
                  </ActionButton>
                ) : undefined}
              />
            )}
            <div className="ch-btn-group">
              <ActionButton
                type="submit"
                variant="primary"
                disabled={!hub.writable || !!createDisabledReason || creating}
                disabledReason={createDisabledReason}
              >
                {creating
                  ? "提交中…"
                  : canQuickStart
                    ? (repairs.length > 0 ? "发起补充修复" : "发起修复任务")
                    : (repairs.length > 0 ? "创建补充修复任务" : "创建修复任务")}
              </ActionButton>
            </div>
          </form>
        </div>
      ) : repairs.length === 0 ? (
        <p className="ch-muted" style={{ margin: 0 }}>
          {active ? "当前账号没有创建修复任务的权限。" : "该故障已恢复或关闭，暂无关联修复任务。"}
        </p>
      ) : null}
    </section>
  );
}

function RepairRecordCard({
  item,
  index,
  nav,
}: {
  item: IncidentRepairView;
  index: number;
  nav: AppNavigation;
}) {
  return (
    <div className="ch-card-subtle ch-form-stack">
      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
        <strong>修复记录 #{index}</strong>
        {item.origin && (
          <span className="ch-code-tag">{INCIDENT_RESPONSE_ORIGIN_LABELS[item.origin] ?? item.origin}</span>
        )}
        <IdChip value={item.task_id} onClick={() => nav.openTask(item.task_id)} />
        {item.response_id && <IdChip label="处置" value={item.response_id} />}
        <span className="ch-muted" style={{ marginLeft: "auto", fontSize: 12 }}>
          <TimeText value={item.created_at} />
        </span>
      </div>
      <KeyValueGrid items={[
        { label: "维护分支", value: <IdChip value={item.maintenance_branch} /> },
        { label: "发布版本", value: <IdChip value={item.source.release_id} onClick={() => nav.openRelease(item.source.release_id)} /> },
        ...(item.source.target_services && item.source.target_services.length > 0 ? [{
          label: "目标服务",
          value: <span className="ch-mono">{item.source.target_services.join("、")}</span>,
        }] : []),
        ...(item.delivery_id ? [{
          label: "关联交付单",
          value: <IdChip value={item.delivery_id} onClick={() => nav.openDelivery(item.delivery_id!)} />,
        }] : []),
        ...(item.created_by ? [{ label: "发起人", value: item.created_by }] : []),
      ]} />
      <div style={{ whiteSpace: "pre-wrap", fontSize: 13 }}>
        <strong>验收要求</strong>{"\n"}{item.acceptance_criteria}
      </div>
      <details className="ch-disclosure">
        <summary>
          <span>查看创建时核实的线上版本与服务快照</span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-disclosure-body ch-form-stack">
          <SourceSummary source={item.source} nav={nav} />
        </div>
      </details>
    </div>
  );
}

function SourceSummary({ source, nav }: { source: RepairSourceView; nav: AppNavigation }) {
  return (
    <>
      <KeyValueGrid items={[
        { label: "环境", value: <>{source.environment_id} · r{source.environment_revision}</> },
        { label: "观测时间", value: <TimeText value={source.observed_at} /> },
        { label: "观测编号", value: <IdChip value={source.observation_id} /> },
        { label: "发布版本", value: <IdChip value={source.release_id} onClick={() => nav.openRelease(source.release_id)} /> },
        { label: "配置", value: <IdChip value={source.config_revision_id} onClick={() => nav.openObject(source.config_revision_id)} /> },
        { label: "数据库修订", value: source.database_revision ?? "无数据库" },
        ...(source.target_services && source.target_services.length > 0 ? [{
          label: "目标服务",
          value: <span className="ch-mono">{source.target_services.join("、")}</span>,
        }] : []),
        { label: "来源仓库", value: <IdChip value={source.repository_id} /> },
        ...(source.source_revision_id ? [{ label: "源码版本", value: <IdChip value={source.source_revision_id} /> }] : []),
        { label: "源码提交", value: <IdChip value={source.source_commit} /> },
        {
          label: "来源构建",
          value: (
            <IdChip
              value={source.build_operation_id}
              onClick={() => nav.openOperation({
                kind: "build",
                operationId: source.build_operation_id,
                autoQuery: true,
              })}
            />
          ),
        },
      ]} />
      <div className="ch-table-wrap">
        <table className="ch-table">
          <thead><tr><th>服务</th><th>实际镜像</th><th>发布版本</th><th>配置</th><th>来源部署</th></tr></thead>
          <tbody>
            {Object.entries(source.services).map(([name, service]) => (
              <tr key={name}>
                <td>{name} · {serviceStateLabels[service.state] ?? service.state}</td>
                <td><IdChip value={service.loaded_image_id} /></td>
                <td><IdChip value={service.release_id} /></td>
                <td><IdChip value={service.config_revision_id} /></td>
                <td>
                  <IdChip
                    value={service.operation_id}
                    onClick={service.operation_id
                      ? () => nav.openOperation({ kind: "deployment", operationId: service.operation_id!, autoQuery: true })
                      : undefined}
                  />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
