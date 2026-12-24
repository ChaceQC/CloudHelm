import { useState, type MouseEvent } from "react";
import { codeOf, HubError, sessionChanged } from "../api";
import { incidentStates, useIncidentQuery } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import type { IncidentRepairView, IncidentStatus, IncidentView, RepairSourceView } from "../types";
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

export function RepairProgress({ progress, nav }: { progress: Progress; nav: AppNavigation }) {
  const { repair_task_id, repair_state, status, resolved_at, integrated_commit, deployed_release_id, deployed_at,
    deployment_id, backmerge_task_id, backmerge_state, backmerge_queue_state } = progress;
  return (
    <section className="ch-card">
      <h3 className="ch-section-title">修复进度</h3>
      <KeyValueGrid items={[
        { label: "修复任务", value: repair_task_id && <>
          <IdChip value={repair_task_id} onClick={() => nav.openTask(repair_task_id)} />
          {repair_state && <StatusBadge value={repair_state} />}
        </> },
        { label: "维护分支合入提交", value: integrated_commit ? <IdChip value={integrated_commit} /> : "尚未合入" },
        { label: "修复上线版本", value: deployed_release_id ? <>
          <IdChip value={deployed_release_id} onClick={() => nav.openObject(deployed_release_id)} />
          <TimeText value={deployed_at} />
        </> : "暂无已验证的部署" },
        ...(deployment_id ? [{ label: "关联部署", value: <IdChip value={deployment_id} onClick={() =>
          nav.openOperation({ kind: "deployment", operationId: deployment_id, autoQuery: true })} /> }] : []),
        { label: "业务恢复", value: <>
          <StatusBadge value={status} label={incidentStates[status]} /> {resolved_at && <TimeText value={resolved_at} />}
        </> },
        { label: "回合并主分支", value: backmerge_task_id ? <>
          <IdChip value={backmerge_task_id} onClick={() => nav.openTask(backmerge_task_id)} />
          {backmerge_state && <StatusBadge value={backmerge_state} />}
          <div>{backmerge_queue_state ? <ActionButton size="sm" onClick={() => nav.openMergeQueue(undefined, backmerge_task_id)}>
            合并队列 <StatusBadge value={backmerge_queue_state} />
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
}: {
  hub: Hub;
  nav: AppNavigation;
  incident: IncidentView;
  route: string;
  reload: number;
  canRequest: boolean;
}) {
  const { data, error } = useIncidentQuery<IncidentRepairView | null>(hub, route + "/repair", reload);
  const [source, setSource] = useState<RepairSourceView>();
  const [checking, setChecking] = useState(false);
  const [failure, setFailure] = useState<{ code: string; ids: string[] }>();
  const checkSource = async (event: MouseEvent<HTMLButtonElement>) => {
    const button = event.currentTarget;
    setChecking(true);
    setFailure(undefined);
    setSource(undefined);
    try {
      setSource(await hub.query<RepairSourceView>(route + "/repair-source", () => button.isConnected));
    } catch (reason) {
      if (!sessionChanged(reason)) setFailure({ code: codeOf(reason), ids: reason instanceof HubError ? reason.blockingObjects : [] });
    } finally {
      setChecking(false);
    }
  };
  if (error) return <ErrorNotice code={error} prefix="查询修复任务失败" />;
  if (data === undefined) return <p className="ch-muted">正在查询修复任务…</p>;
  const active = incident.status === "investigating" || incident.status === "observing";
  return (
    <section className="ch-card">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">{data ? "已创建修复任务" : "从线上版本创建修复任务"}</h3>
        {!data && (
          <ActionButton size="sm" disabled={checking} onClick={checkSource}>
            {checking ? "核对中…" : source ? "重新核对线上版本" : "核对线上版本"}
          </ActionButton>
        )}
      </div>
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
          <p className="ch-muted">请先核对目标机上的服务和源码。Hub 会从已核实的提交新建维护分支。</p>
          {failure && (
            <ErrorNotice
              code={failure.code}
              prefix="无法确认线上版本"
              action={failure.ids.map(id => <IdChip key={id} value={id} />)}
            />
          )}
          {source && <SourceSummary source={source} nav={nav} />}
          {canRequest && active && (
            <form
              className="ch-form-stack"
              onSubmit={event => {
                event.preventDefault();
                if (source) {
                  void hub.command(route + "/repair", {
                    observation_id: source.observation_id,
                    acceptance_criteria: String(new FormData(event.currentTarget).get("criteria")).trim(),
                  });
                }
              }}
            >
              <label className="ch-field">
                <span className="ch-field-label">验收要求</span>
                <textarea className="ch-textarea" name="criteria" maxLength={2048} required />
                <span className="ch-field-hint">说明如何复现并验证修复。</span>
              </label>
              <div className="ch-btn-group">
                <ActionButton
                  type="submit"
                  variant="primary"
                  disabled={!source || !hub.writable}
                  disabledReason={source ? hub.whyCannot() : "请先核对线上版本"}
                >
                  创建修复任务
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
        { label: "发布版本", value: <IdChip value={source.release_id} onClick={() => nav.openObject(source.release_id)} /> },
        { label: "配置", value: <IdChip value={source.config_revision_id} onClick={() => nav.openObject(source.config_revision_id)} /> },
        { label: "数据库修订", value: source.database_revision ?? "无数据库" },
        { label: "来源仓库", value: <IdChip value={source.repository_id} /> },
        { label: "源码提交", value: <IdChip value={source.source_commit} /> },
        { label: "原任务", value: <IdChip value={source.original_task_id} onClick={() => nav.openTask(source.original_task_id)} /> },
        {
          label: "来源构建",
          value: <IdChip value={source.build_operation_id} onClick={() => nav.openOperation({
            kind: "build", operationId: source.build_operation_id, ownerId: source.original_task_id, autoQuery: true,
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
