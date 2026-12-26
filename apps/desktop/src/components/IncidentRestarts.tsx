import type { IncidentQueryResult } from "../lib/incidents";
import type { AppNavigation } from "../lib/navigation";
import type { EnvironmentView, IncidentView, RestartListView } from "../types";
import type { Hub } from "../useHub";
import { EnvironmentRestartsPanel } from "./EnvironmentRestartsPanel";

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
  onChanged,
}: IncidentRestartProps) {
  return (
    <EnvironmentRestartsPanel
      id="incident-restarts"
      hub={hub}
      nav={nav}
      projectId={incident.project_id}
      bindingId={incident.binding_id}
      envName={incident.environment_id}
      environmentRevision={environmentRevision}
      envDetail={envDetail}
      incidentId={incident.incident_id}
      incidentStatus={incident.status}
      services={services}
      affectedServices={incident.affected_services ?? []}
      restartsQuery={restartsQuery}
      reload={reload}
      onChanged={onChanged}
    />
  );
}
