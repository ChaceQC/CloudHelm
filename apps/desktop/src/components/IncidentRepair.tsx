import { useEffect, useRef, useState } from "react";
import { codeOf, HubError, sessionChanged } from "../api";
import { type IncidentQueryResult, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import { useCommandAction } from "../lib/useCommandAction";
import type { IncidentRepairView, IncidentStatus, IncidentView, PendingCommand, RepairSourceView } from "../types";
import type { Hub } from "../useHub";
import { ActionButton, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

export interface Progress {
  status: IncidentStatus; resolved_at: string | null;
  repair_task_id: string | null; repair_state: string | null; integrated_commit: string | null;
  deployed_release_id: string | null; deployment_id: string | null; deployed_at: string | null;
  backmerge_task_id: string | null; backmerge_state: string | null; backmerge_queue_state: string | null;
}

const serviceStateLabels: Record<string, string> = {
  running: "运行中",
  stopped: "已停止",
  completed: "已完成",
};

export function defaultRepairCriteria(incident: IncidentView): string {
  return `修复线上故障：${incident.impact}，确保探测与全部正式验收项恢复通过。`.slice(0, 2048);
}

export function RepairProgress({ progress, nav }: { progress: Progress; nav: AppNavigation }) {
  const { repair_task_id, repair_state, status, resolved_at, integrated_commit, deployed_release_id, deployed_at,
    deployment_id, backmerge_task_id, backmerge_state, backmerge_queue_state } = progress;
  return (
    <section className="ch-card">
      <h3 className="ch-section-title">修复进度</h3>
      <KeyValueGrid items={[
        { label: "修复任务", value: repair_task_id && <>
          <IdChip value={repair_task_id} onClick={() => nav.openTask(repair_task_id)} />
          {repair_state && <StatusBadge value={repair_state} domain="task" />}
        </> },
        { label: "维护分支合入提交", value: integrated_commit ? <IdChip value={integrated_commit} /> : "尚未合入" },
        { label: "修复上线版本", value: deployed_release_id ? <>
          <IdChip value={deployed_release_id} onClick={() => nav.openRelease(deployed_release_id)} />
          <TimeText value={deployed_at} />
        </> : "暂无已验证的部署" },
        ...(deployment_id ? [{ label: "关联部署", value: <IdChip value={deployment_id} onClick={() =>
          nav.openOperation({ kind: "deployment", operationId: deployment_id, autoQuery: true })} /> }] : []),
        { label: "业务恢复", value: <>
          <StatusBadge value={status} domain="incident" /> {resolved_at && <TimeText value={resolved_at} />}
        </> },
        { label: "回合并主分支", value: backmerge_task_id ? <>
          <IdChip value={backmerge_task_id} onClick={() => nav.openTask(backmerge_task_id)} />
          {backmerge_state && <StatusBadge value={backmerge_state} domain="task" />}
          <div>{backmerge_queue_state ? <ActionButton size="sm" onClick={() => nav.openMergeQueue(undefined, backmerge_task_id)}>
            合并队列 <StatusBadge value={backmerge_queue_state} domain="review" />
          </ActionButton> : "尚未入队"}</div>
        </> : "尚未创建回合并任务" },
      ]} />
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
  repairQuery,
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
  repairQuery?: IncidentQueryResult<IncidentRepairView | null>;
  onChanged?: () => void;
}) {
  const fallback = useIncidentQuery<IncidentRepairView | null>(
    hub,
    route + "/repair",
    reload,
    repairQuery === undefined,
  );
  const query = repairQuery ?? fallback;
  const { data, error, refreshError, reload: reloadRepair } = query;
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
    createAction.clearError();
  }, [incident.incident_id]);

  const checkSource = async () => {
    setChecking(true);
    setFailure(undefined);
    try {
      const next = await hub.query<RepairSourceView>(route + "/repair-source", () => mountedRef.current);
      if (mountedRef.current) setSource(next);
    } catch (reason) {
      if (mountedRef.current && !sessionChanged(reason)) {
        setFailure({ code: codeOf(reason), ids: reason instanceof HubError ? reason.blockingObjects : [] });
      }
    } finally {
      if (mountedRef.current) setChecking(false);
    }
  };

  if (error && data === undefined) {
    return (
      <ErrorNotice
        code={error}
        prefix="查询修复任务失败"
        action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadRepair}>重试</button>}
      />
    );
  }
  if (data === undefined) return <p className="ch-muted">正在查询修复任务…</p>;

  const active = incident.status === "investigating" || incident.status === "observing";
  const hasPermission = canQuickStart || (canRequest && hub.can("incident.request", createLockKey));
  const createDisabledReason = (
    !active
      ? "只有排查中或观察中的故障可发起修复"
      : releaseMissing
        ? "未关联线上版本"
        : !hasPermission
          ? (hub.whyCannot("incident.request", createLockKey) ?? "当前账号没有发起修复的权限")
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
      reloadRepair();
      onChanged?.();
      void hub.refreshInbox();
    } else if (outcome.error) {
      createAction.setError(outcome.error);
    }
  };

  return (
    <section className="ch-card" id="incident-repair">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">{data ? "已创建修复任务" : "从线上版本创建修复任务"}</h3>
        {!data && (
          <ActionButton size="sm" disabled={checking || releaseMissing} disabledReason={releaseMissing ? "未关联线上版本" : undefined} onClick={() => { void checkSource(); }}>
            {checking ? "核对中…" : source ? "重新核对线上版本" : "核对线上版本"}
          </ActionButton>
        )}
      </div>
      {refreshError && (
        <ErrorNotice
          tone="warn"
          code={refreshError}
          prefix="刷新修复任务失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadRepair}>重试</button>}
        />
      )}
      {data ? (
        <>
          <KeyValueGrid items={[
            { label: "修复任务", value: <IdChip value={data.task_id} onClick={() => nav.openTask(data.task_id)} /> },
            { label: "创建时间", value: <TimeText value={data.created_at} /> },
            { label: "维护分支", value: <IdChip value={data.maintenance_branch} /> },
          ]} />
          <div style={{ whiteSpace: "pre-wrap" }}><strong>验收要求</strong>{"\n"}{data.acceptance_criteria}</div>
          <h4 className="ch-section-title">创建任务时核实的线上版本</h4>
          <SourceSummary source={data.source} nav={nav} />
        </>
      ) : (
        <>
          <p className="ch-muted" style={{ margin: 0 }}>
            {canQuickStart
              ? "可直接基于线上版本创建并启动修复任务，也可先点击右上角「核对线上版本」预览当前运行的提交与镜像。"
              : "请先核对目标机上的服务和源码。Hub 会从已核实的提交新建维护分支。"}
          </p>
          {failure && (
            <ErrorNotice
              code={failure.code}
              prefix="无法确认线上版本"
              action={failure.ids.map(id => <IdChip key={id} value={id} />)}
            />
          )}
          {source && <SourceSummary source={source} nav={nav} />}
          {active && (canRequest || canQuickStart) && (
            <form
              className="ch-form-stack"
              onSubmit={event => {
                event.preventDefault();
                if (creating || createDisabledReason) return;
                void (async () => {
                  const trimmed = criteria.trim();
                  const outcome = canQuickStart
                    ? await createAction.run(
                        route + "/repair/quick-start",
                        {
                          ...(source ? { observation_id: source.observation_id } : {}),
                          ...(trimmed ? { acceptance_criteria: trimmed } : {}),
                        },
                        "POST",
                        { lockKey: createLockKey },
                      )
                    : await createAction.run(
                        route + "/repair",
                        {
                          observation_id: source!.observation_id,
                          acceptance_criteria: trimmed || defaultRepairCriteria(incident),
                        },
                        "POST",
                        { lockKey: createLockKey },
                      );
                  if (outcome.ok) {
                    setCriteria("");
                    reloadRepair();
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
                  {creating ? "提交中…" : canQuickStart ? "发起修复任务" : "创建修复任务"}
                </ActionButton>
              </div>
            </form>
          )}
        </>
      )}
    </section>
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
        { label: "来源仓库", value: <IdChip value={source.repository_id} /> },
        ...(source.source_revision_id ? [{ label: "源码版本", value: <IdChip value={source.source_revision_id} /> }] : []),
        { label: "源码提交", value: <IdChip value={source.source_commit} /> },
        {
          label: "原任务",
          value: source.original_task_id
            ? <IdChip value={source.original_task_id} onClick={() => nav.openTask(source.original_task_id!)} />
            : <span className="ch-muted">无（直接源码发布）</span>,
        },
        {
          label: "来源构建",
          value: <IdChip value={source.build_operation_id} onClick={() => nav.openOperation({
            kind: "build", operationId: source.build_operation_id, ownerId: source.original_task_id ?? undefined, autoQuery: true,
          })} />,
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
                  <IdChip value={service.operation_id} onClick={() =>
                    nav.openOperation({ kind: "deployment", operationId: service.operation_id, autoQuery: true })} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
