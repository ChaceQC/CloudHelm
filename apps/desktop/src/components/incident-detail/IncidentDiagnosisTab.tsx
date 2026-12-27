import type { IncidentQueryResult } from "../../lib/incidents";
import type { AppNavigation } from "../../lib/navigation";
import { useUxMode } from "../../lib/uxMode";
import type {
  EnvironmentView,
  IncidentDetailView,
  IncidentRepairListView,
  RestartListView,
} from "../../types";
import type { Hub } from "../../useHub";
import { IncidentInvestigation, type Investigation } from "../IncidentInvestigation";
import { IncidentRepair, RepairProgress, type Progress } from "../IncidentRepair";
import { IncidentRestarts } from "../IncidentRestarts";
import { ActionButton, Callout, ErrorNotice } from "../Primitives";
import { IncidentResponseTimeline, RemediationCard } from "./IncidentResponseTimeline";

export function IncidentDiagnosisTab({
  hub,
  nav,
  route,
  reload,
  data,
  canRequest,
  canQuickStartRepair,
  releaseMissing,
  environmentRevision,
  envDetail,
  restartServices,
  progress,
  investigation,
  restarts,
  repairs,
  onRetryProgress,
  onRefreshAll,
  onInvestigationStarted,
  onJumpSection,
  onJumpInvestigationTarget,
}: {
  hub: Hub;
  nav: AppNavigation;
  route: string;
  reload: number;
  data: IncidentDetailView;
  canRequest: boolean;
  canQuickStartRepair: boolean;
  releaseMissing: boolean;
  environmentRevision: number;
  envDetail: EnvironmentView | null;
  restartServices: string[];
  progress: IncidentQueryResult<Progress>;
  investigation: IncidentQueryResult<Investigation>;
  restarts: IncidentQueryResult<RestartListView>;
  repairs: IncidentQueryResult<IncidentRepairListView>;
  onRetryProgress: () => void;
  onRefreshAll: () => void;
  onInvestigationStarted: () => void;
  onJumpSection: (sectionId: "incident-restarts" | "incident-repair" | "incident-investigation") => void;
  onJumpInvestigationTarget: (target: "restarts" | "rollback" | "repair" | "evidence" | "probes") => void;
}) {
  const { isExpert, toggleMode } = useUxMode();
  const { incident, recovery, services } = data;
  const hasBusinessProbes = data.has_business_probes ?? incident.has_business_probes ?? true;
  const currentRuntime = data.current_runtime ?? null;
  const responses = data.responses ?? [];
  const remediation = data.remediation ?? null;
  const scope = { incident, hub, nav, route, reload };

  return (
    <div className="ch-form-stack">
      {!hasBusinessProbes && (
        <Callout
          tone="warn"
          title="当前环境未配置业务探针"
          action={(
            <ActionButton size="sm" onClick={() => nav.openDeploy(incident.binding_id, "environments")}>
              前往配置探针
            </ActionButton>
          )}
        >
          {data.recovery_note || "环境没有启用的业务健康探针，系统无法自动确认业务已经恢复。请人工确认服务状态或为环境补配健康探针。"}
        </Callout>
      )}
      {hasBusinessProbes && data.recovery_note && (
        <Callout tone="warn" title="恢复观察说明">{data.recovery_note}</Callout>
      )}
      {incident.status !== "closed" && recovery.length > 0 && (
        <Callout tone="warn" title="待满足的恢复条件">
          {recovery.map(line => <div key={line}>{line}</div>)}
        </Callout>
      )}
      {remediation && <RemediationCard remediation={remediation} nav={nav} />}

      <IncidentResponseTimeline
        responses={responses}
        nav={nav}
        onJumpInvestigation={() => onJumpSection("incident-investigation")}
        onJumpRestarts={() => onJumpSection("incident-restarts")}
      />

      {progress.error && !progress.data && (
        <ErrorNotice
          code={progress.error}
          prefix="查询修复进度失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={onRetryProgress}>重试</button>}
        />
      )}
      {progress.refreshError && (
        <ErrorNotice
          tone="warn"
          code={progress.refreshError}
          prefix="刷新修复进度失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={progress.reload}>重试</button>}
        />
      )}
      {progress.data && <RepairProgress nav={nav} progress={progress.data} />}

      <IncidentInvestigation
        {...scope}
        canRequest={canRequest}
        progress={progress.data}
        investigation={investigation}
        restarts={restarts}
        onInvestigationStarted={onInvestigationStarted}
        onReview={onJumpInvestigationTarget}
      />

      <IncidentRestarts
        hub={hub}
        nav={nav}
        incident={incident}
        environmentRevision={environmentRevision}
        envDetail={envDetail}
        reload={reload}
        services={restartServices}
        restartsQuery={restarts}
        responses={responses}
        onChanged={onRefreshAll}
      />

      <IncidentRepair
        {...scope}
        canRequest={canRequest}
        canQuickStart={canQuickStartRepair}
        releaseMissing={releaseMissing}
        availableServices={services}
        currentRuntime={currentRuntime}
        repairsQuery={repairs}
        onChanged={onRefreshAll}
      />

      {!isExpert && (
        <div className="ch-expert-banner">
          <span>当前为日常模式：通知底层尝试记录、运行态快照与应急预算优先排队默认收起在对应页签的专家区。</span>
          <button type="button" className="ch-btn ch-btn-sm" onClick={toggleMode}>
            切换专家模式全展开
          </button>
        </div>
      )}
    </div>
  );
}
