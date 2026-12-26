import { objectPath } from "../api";
import type { Json, ResourceVector } from "../types";
import type { Hub } from "../useHub";
import { useCommandAction } from "./useCommandAction";
import { useScopedQuery } from "./useScopedQuery";

export type PreauthorizationAction = "deploy" | "restart" | "rollback" | "repair" | "backup";

export interface AuthorizationScope {
  source_id: string;
  target_branch: string;
  actions: PreauthorizationAction[];
  configuration_plan_id: string | null;
  resources: ResourceVector;
  migration: "none" | "alembic";
  expires_at: string;
}

export interface EnvironmentAuthorization extends Json {
  project_id: string;
  binding_id: string;
  revision: number;
  command_id: string | null;
  scope: AuthorizationScope | null;
  updated_by: string | null;
  updated_at: string | null;
}

export function useEnvironmentAuthorization(hub: Hub, projectId: string, bindingId: string) {
  const route = `${objectPath(projectId, "environments", bindingId)}/preauthorization`;
  const query = useScopedQuery<EnvironmentAuthorization>({
    hub,
    route,
    deps: [(hub.domainRevs.environmentById[bindingId] ?? 0) + hub.domainRevs.environments],
  });
  const action = useCommandAction(hub);
  const lockKey = `POST:${route}`;

  async function save(revision: number, scope: AuthorizationScope | null) {
    const result = await action.run(route, { expected_revision: revision, scope });
    if (result.ok && result.receipt) {
      query.setData(result.receipt.result as EnvironmentAuthorization);
    }
    return result.ok;
  }

  return { query, action, save, lockKey };
}
