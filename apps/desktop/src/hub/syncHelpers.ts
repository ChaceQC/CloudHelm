import { invalidateQueryCache } from "../lib/queryCache";
import { isDeleteEvent, type PendingEventEffects } from "../lib/syncDomains";
import type { Batch, SyncEvent } from "../types";
import { EVENT_LIMIT, type SyncScope } from "./types";

export function invalidateEffectsCache(
  generation: string,
  projectId: string,
  effects: PendingEventEffects,
): void {
  if (effects.project) {
    invalidateQueryCache(generation, "/api/projects");
    invalidateQueryCache(generation, "/api/model-configs");
    return;
  }
  if (!projectId) {
    invalidateQueryCache(generation);
    return;
  }
  const encoded = encodeURIComponent(projectId);
  if (effects.overview) invalidateQueryCache(generation, `/api/projects/${encoded}/overview`);
  if (effects.inbox) invalidateQueryCache(generation, `/api/projects/${encoded}/inbox`);
  if (effects.tasks) {
    invalidateQueryCache(generation, `/api/projects/${encoded}/tasks`);
    invalidateQueryCache(generation, "/api/tasks/");
    invalidateQueryCache(generation, "/api/human-tests/");
    invalidateQueryCache(generation, "/api/workspaces/");
  }
  if (effects.mergeQueue) {
    invalidateQueryCache(generation, `/api/projects/${encoded}/merge-queue`);
    invalidateQueryCache(generation, "/api/merge-queue/");
  }
  if (effects.operations) invalidateQueryCache(generation, `/api/projects/${encoded}/operations`);
  if (effects.deliveries) invalidateQueryCache(generation, `/api/projects/${encoded}/deliveries`);
  if (effects.releases) invalidateQueryCache(generation, `/api/projects/${encoded}/releases`);
  if (effects.deployments) {
    invalidateQueryCache(generation, `/api/projects/${encoded}/deployment-plans`);
    invalidateQueryCache(generation, `/api/projects/${encoded}/deployment-operations`);
  }
  if (effects.environments || effects.bindingIds.size > 0) {
    invalidateQueryCache(generation, `/api/projects/${encoded}/environments`);
  }
  if (effects.incidents) invalidateQueryCache(generation, `/api/projects/${encoded}/incidents`);
  if (effects.actions) invalidateQueryCache(generation, `/api/projects/${encoded}/github-actions`);
}

export function isValidSyncBatch(batch: Batch | null, scope: SyncScope): batch is Batch {
  if (!batch) return false;
  if (batch.schema_revision !== "sync-r1" || batch.stream_id !== scope.streamId) return false;
  if (!Number.isSafeInteger(batch.cursor) || batch.cursor < scope.consumedCursor) return false;
  if (!Array.isArray(batch.events) || batch.events.length > 32) return false;
  const sequential = batch.events.every((e, i) =>
    e.project_id === scope.projectId
    && e.cursor === scope.consumedCursor + i + 1
    && Number.isSafeInteger(e.aggregate_version)
    && e.aggregate_version >= 0);
  if (!sequential) return false;
  return batch.cursor === (batch.events.at(-1)?.cursor ?? scope.consumedCursor);
}

export function processBatchEvents(batch: Batch, scope: SyncScope): {
  recent: SyncEvent[];
  deletedBatch: Array<{ kind: string; id: string; version: number }>;
  shouldClosePreviews: boolean;
} {
  const shouldClosePreviews = batch.events.some(
    event => event.event_type === "preview.revocation_requested"
      || event.event_type === "preview.stop_requested",
  );

  const deletedBatch: Array<{ kind: string; id: string; version: number }> = [];
  const recent: SyncEvent[] = [];

  for (const event of batch.events) {
    if (event.aggregate_kind === "agent_run") {
      if ((scope.runVersions.get(event.aggregate_id) ?? -1) >= event.aggregate_version) continue;
      scope.runVersions.delete(event.aggregate_id);
      scope.runVersions.set(event.aggregate_id, event.aggregate_version);
      if (scope.runVersions.size > EVENT_LIMIT) {
        scope.runVersions.delete(scope.runVersions.keys().next().value!);
      }
    }
    if (isDeleteEvent(event)) {
      deletedBatch.push({
        kind: event.aggregate_kind,
        id: event.aggregate_id,
        version: event.aggregate_version,
      });
    }
    recent.push(event);
  }

  return { recent, deletedBatch, shouldClosePreviews };
}
