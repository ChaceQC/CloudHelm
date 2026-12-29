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
import { IconChevronDown } from "../Icons";
import { IncidentInvestigation, type Investigation } from "../IncidentInvestigation";
import { IncidentRepair, RepairProgress, type Progress } from "../IncidentRepair";
import { IncidentRestarts } from "../IncidentRestarts";
import { ActionButton, Callout, ErrorNotice } from "../Primitives";
import {
  hasActiveOrUsedRemediation,
  IncidentResponseTimeline,
  RemediationCard,
} from "./IncidentResponseTimeline";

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
  const { isExpert } = useUxMode();
  const { incident, recovery, services } = data;
  const isClosed = incident.status === "closed";
  const hasBusinessProbes = data.has_business_probes ?? incident.has_business_probes ?? true;
  const currentRuntime = data.current_runtime ?? null;
  const responses = data.responses ?? [];
  const remediation = data.remediation ?? null;
  const scope = { incident, hub, nav, route, reload };

  const showRemediation = Boolean(remediation && (isExpert || hasActiveOrUsedRemediation(remediation)));
  const hasActionRecords = (restarts.data?.items.length ?? 0) > 0 || (repairs.data?.items.length ?? 0) > 0;
  const collapseClosedActions = isClosed && !isExpert && !hasActionRecords;

  return (
    <div className="ch-form-stack">
      {!isClosed && !hasBusinessProbes && (
        <Callout
          tone="warn"
          title="当前环境未配置业务探针"
          action={(
            <ActionButton size="sm" onClick={() => nav.openDeploy(incident.binding_id, "environments")}>
              前往配置探针
            </ActionButton>
          )}
        >
          {data.recovery_note || "环境没有启用的业务健康探针，无法自动确认业务恢复。"}
        </Callout>
      )}
      {!isClosed && hasBusinessProbes && data.recovery_note && (
        <Callout
          tone={incident.status === "resolved" && recovery.length === 0 ? "success" : "warn"}
          title="恢复观察说明"
        >
          {data.recovery_note}
        </Callout>
      )}
      {!isClosed && recovery.length > 0 && (
        <Callout tone="warn" title="待满足的恢复条件">
          {recovery.map(line => <div key={line}>{line}</div>)}
        </Callout>
      )}
      {showRemediation && remediation && <RemediationCard remediation={remediation} nav={nav} />}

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

      {collapseClosedActions ? (
        <details className="ch-diag-disclosure">
          <summary>
            <span>重启与代码修复记录（无记录）</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-diag-disclosure-body ch-form-stack">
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
          </div>
        </details>
      ) : (
        <>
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
        </>
      )}

      {responses.length === 0 && !isClosed && (
        <p className="ch-inc-empty-footnote">暂未记录处置动作。</p>
      )}
    </div>
  );
}
