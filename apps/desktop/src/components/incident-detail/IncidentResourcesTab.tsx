import type { IncidentQueryResult } from "../../lib/incidents";
import type { AppNavigation } from "../../lib/navigation";
import { INCIDENT_SOURCE_LABELS } from "../../lib/status";
import { useUxMode } from "../../lib/uxMode";
import type { IncidentDetailView, IncidentView } from "../../types";
import type { Hub } from "../../useHub";
import { IconChevronDown } from "../Icons";
import type { Progress } from "../IncidentRepair";
import { IncidentResources } from "../IncidentResources";
import { ErrorNotice, IdChip, KeyValueGrid, TimeText } from "../Primitives";
import { IncidentLiveSourceCard } from "./IncidentLiveSourceAndProbes";

export function IncidentResourcesTab({
  hub,
  nav,
  route,
  reload,
  data,
  nextIncident,
  repairTaskIds,
  canApprove,
  progress,
  onRetryProgress,
  onSelectIncident,
}: {
  hub: Hub;
  nav: AppNavigation;
  route: string;
  reload: number;
  data: IncidentDetailView;
  nextIncident: IncidentView | undefined;
  repairTaskIds: string[];
  canApprove: boolean;
  progress: IncidentQueryResult<Progress>;
  onRetryProgress: () => void;
  onSelectIncident: (id: string) => void;
}) {
  const { isExpert } = useUxMode();
  const { incident } = data;
  const incidentLiveSource = data.incident_live_source ?? incident.live_source ?? null;
  const currentRuntime = data.current_runtime ?? null;
  const ownerDisplay = incident.owner_display_name ?? incident.owner_id ?? "未认领";
  const ackedByDisplay = incident.acknowledged_by_display_name ?? incident.acknowledged_by;

  return (
    <div className="ch-form-stack">
      <section className="ch-card">
        <h3 className="ch-section-title">事故基本信息</h3>
        <KeyValueGrid items={[
          { label: "处理人", value: <span title={incident.owner_id ?? undefined}>{ownerDisplay}</span> },
          { label: "故障编号", value: <IdChip value={incident.incident_id} /> },
          { label: "故障来源", value: INCIDENT_SOURCE_LABELS[incident.source] ?? incident.source },
          { label: "受影响服务", value: incident.affected_services?.length ? incident.affected_services.join("、") : "未指定" },
          { label: "首次异常", value: <TimeText value={incident.first_failed_at} /> },
          { label: "发现故障", value: <TimeText value={incident.opened_at} /> },
          ...(incident.last_observed_at ? [{ label: "最后观测时间", value: <TimeText value={incident.last_observed_at} /> }] : []),
          ...(incident.acknowledged_at ? [{
            label: "人工确认",
            value: (
              <span title={incident.acknowledged_by ?? undefined}>
                {ackedByDisplay ?? "已确认"} · <TimeText value={incident.acknowledged_at} />
              </span>
            ),
          }] : []),
          ...(incident.resolved_at ? [{ label: "业务恢复", value: <TimeText value={incident.resolved_at} /> }] : []),
          ...(incident.closed_at ? [{ label: "关闭故障", value: <TimeText value={incident.closed_at} /> }] : []),
          ...(incident.previous_id ? [{
            label: "关联前次事故 / 复发自",
            value: <IdChip value={incident.previous_id} onClick={() => onSelectIncident(incident.previous_id!)} />,
          }] : []),
          ...(nextIncident ? [{
            label: "后续复发事故",
            value: <IdChip value={nextIncident.incident_id} onClick={() => onSelectIncident(nextIncident.incident_id)} />,
          }] : []),
        ]} />
      </section>

      <details className="ch-expert-section" open={isExpert}>
        <summary>
          <span className="ch-row">
            <span>底层运行态快照与触发样本</span>
            {!isExpert && <span className="ch-code-tag">专家明细</span>}
          </span>
          <IconChevronDown size={14} />
        </summary>
        <div className="ch-expert-section-body">
          <IncidentLiveSourceCard
            title="建单时固化的线上来源与触发样本"
            source={incidentLiveSource}
            triggerSample={incident.trigger_sample ?? null}
            emptyText="建单时未记录线上版本快照。"
            nav={nav}
          />
          <IncidentLiveSourceCard
            title="环境当前实际运行态"
            source={currentRuntime}
            emptyText="暂未获取到环境当前的运行态快照。"
            nav={nav}
          />
        </div>
      </details>

      <details className="ch-expert-section" open={isExpert}>
        <summary>
          <span className="ch-row">
            <span>紧急优先排队与应急预算</span>
            {!isExpert && <span className="ch-code-tag">专家明细</span>}
          </span>
          <IconChevronDown size={14} />
        </summary>
        <div className="ch-expert-section-body">
          {progress.refreshError && (
            <ErrorNotice
              tone="warn"
              code={progress.refreshError}
              prefix="刷新关联任务与应急预算失败"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={progress.reload}>重试</button>}
            />
          )}
          {progress.error && !progress.data ? (
            <ErrorNotice
              code={progress.error}
              prefix="读取关联任务与应急预算失败"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={onRetryProgress}>重试</button>}
            />
          ) : progress.data ? (
            <IncidentResources
              hub={hub}
              nav={nav}
              route={route}
              reload={reload}
              incident={incident}
              repairTaskIds={repairTaskIds}
              defaultTaskId={progress.data.repair_task_id}
              canApprove={canApprove}
            />
          ) : (
            <p className="ch-muted">正在读取关联任务与应急预算…</p>
          )}
        </div>
      </details>
    </div>
  );
}
