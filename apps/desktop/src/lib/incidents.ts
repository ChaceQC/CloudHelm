import type { IncidentView } from "../types";
import type { Hub } from "../useHub";
import type { AppNavigation } from "./navigation";
import { useScopedQuery } from "./useScopedQuery";

export const amountPattern = "(0|[1-9][0-9]{0,15})([.][0-9]{1,8})?";

export interface IncidentProps {
  hub: Hub;
  nav: AppNavigation;
  incident: IncidentView;
  route: string;
  reload: number;
}

export function useIncidentQuery<T>(hub: Hub, route: string, reload: number, enabled = true) {
  const query = useScopedQuery<T>({
    hub,
    route,
    enabled,
    deps: [hub.domainRevs.incidents, reload],
  });
  return {
    data: query.data,
    error: query.error,
    refreshError: query.refreshError,
    loading: query.loading,
    refreshing: query.refreshing,
    reload: query.reload,
  };
}

export type IncidentQueryResult<T> = ReturnType<typeof useIncidentQuery<T>>;
