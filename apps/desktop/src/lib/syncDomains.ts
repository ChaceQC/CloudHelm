import type { ProjectEnvironmentRef, SyncEvent } from "../types";

export interface DomainRevs {
  overview: number;
  tasks: number;
  inbox: number;
  releases: number;
  deployments: number;
  environments: number;
  environmentById: Record<string, number>;
  incidents: number;
  operations: number;
  deliveries: number;
  mergeQueue: number;
  project: number;
  actions: number;
}

export const INITIAL_DOMAIN_REVS: DomainRevs = {
  overview: 0,
  tasks: 0,
  inbox: 0,
  releases: 0,
  deployments: 0,
  environments: 0,
  environmentById: {},
  incidents: 0,
  operations: 0,
  deliveries: 0,
  mergeQueue: 0,
  project: 0,
  actions: 0,
};

export interface PendingEventEffects {
  overview: boolean;
  inbox: boolean;
  tasks: boolean;
  releases: boolean;
  deployments: boolean;
  environments: boolean;
  incidents: boolean;
  operations: boolean;
  deliveries: boolean;
  mergeQueue: boolean;
  project: boolean;
  actions: boolean;
  bindingIds: Set<string>;
}

export function createEmptyEffects(): PendingEventEffects {
  return {
    overview: false,
    inbox: false,
    tasks: false,
    releases: false,
    deployments: false,
    environments: false,
    incidents: false,
    operations: false,
    deliveries: false,
    mergeQueue: false,
    project: false,
    actions: false,
    bindingIds: new Set<string>(),
  };
}

const TASK_KINDS = new Set([
  "task", "agent_run", "workspace", "workspace_development_environment",
  "candidate", "verification", "product_check", "human_test", "human_test_session",
  "preview", "preview_authorization", "rework_issue", "build", "resource_reservation",
]);

const MERGE_KINDS = new Set(["integration", "git_push", "git_push_config"]);

const RELEASE_KINDS = new Set([
  "release", "release_validation", "source_acceptance", "build", "artifact_runtime",
]);

const DEPLOYMENT_KINDS = new Set([
  "deployment", "deployment_plan", "delivery", "delivery_config", "config_todo",
  "maintenance", "environment_restart", "environment_backup", "environment_restore",
  "environment_authorization", "probe-policy", "artifact_runtime",
]);

const ENVIRONMENT_KINDS = new Set([
  "delivery", "delivery_config", "deployment", "deployment_plan", "config_todo",
  "environment_restart", "environment_backup", "environment_restore",
  "environment_authorization", "probe-policy", "maintenance", "incident", "incident_restart",
]);

const INCIDENT_KINDS = new Set([
  "incident", "incident_investigation", "incident_repair", "incident_restart",
  "incident_response", "environment_restart", "emergency_budget", "emergency_priority",
  "probe-policy", "notification_policy",
]);

const OPERATION_KINDS = new Set([
  "build", "workspace", "workspace_development_environment", "repository", "source_revision",
  "deployment", "deployment_plan", "release_validation", "verification", "integration",
  "preview", "preview_authorization", "git_push", "github_actions",
  "environment_restart", "environment_backup", "environment_restore", "resource_reservation",
]);

const DELIVERY_KINDS = new Set([
  "delivery", "delivery_config", "task", "integration", "git_push", "build",
  "verification", "release_validation", "source_acceptance", "release",
  "deployment_plan", "deployment", "config_todo", "incident", "incident_repair", "incident_restart",
  "human_test", "human_test_session",
]);

const PROJECT_KINDS = new Set([
  "project", "repository", "source_revision", "source_acceptance", "deployment_analysis",
]);

const OVERVIEW_KINDS = new Set([
  "project", "task", "release", "deployment_plan", "deployment", "delivery",
  "delivery_config", "config_todo", "incident", "human_test", "human_test_session",
  "maintenance", "environment_authorization", "environment_restart",
]);

const INBOX_KINDS = new Set([
  "task", "agent_run", "work_item", "human_test", "human_test_session", "rework_issue",
  "deployment_plan", "deployment", "delivery", "delivery_config", "config_todo",
  "incident", "incident_investigation", "incident_repair", "incident_restart",
  "integration", "release", "release_validation",
]);

export function collectEventEffects(
  target: PendingEventEffects,
  batchEvents: SyncEvent[],
  environments: readonly ProjectEnvironmentRef[],
): void {
  const envByBinding = new Map(environments.map(env => [env.binding_id, env]));
  const envByOp = new Map<string, string>();
  for (const env of environments) {
    if (env.active_operation_id) envByOp.set(env.active_operation_id, env.binding_id);
  }

  for (const ev of batchEvents) {
    const kind = ev.aggregate_kind;
    if (TASK_KINDS.has(kind)) target.tasks = true;
    if (MERGE_KINDS.has(kind)) target.mergeQueue = true;
    if (RELEASE_KINDS.has(kind)) target.releases = true;
    if (DEPLOYMENT_KINDS.has(kind)) target.deployments = true;
    if (ENVIRONMENT_KINDS.has(kind)) target.environments = true;
    if (INCIDENT_KINDS.has(kind)) target.incidents = true;
    if (OPERATION_KINDS.has(kind)) target.operations = true;
    if (DELIVERY_KINDS.has(kind)) target.deliveries = true;
    if (PROJECT_KINDS.has(kind)) target.project = true;
    if (kind === "github_actions") target.actions = true;
    if (OVERVIEW_KINDS.has(kind)) target.overview = true;
    if (INBOX_KINDS.has(kind)) target.inbox = true;

    if (ENVIRONMENT_KINDS.has(kind)) {
      if (envByBinding.has(ev.aggregate_id)) {
        target.bindingIds.add(ev.aggregate_id);
      } else if (envByOp.has(ev.aggregate_id)) {
        target.bindingIds.add(envByOp.get(ev.aggregate_id)!);
      } else if (
        kind === "delivery_config"
        || kind === "probe-policy"
        || kind === "environment_restart"
        || kind === "environment_backup"
        || kind === "environment_restore"
        || kind === "environment_authorization"
      ) {
        target.bindingIds.add(ev.aggregate_id);
      }
    }
  }
}

export function applyEffectsToDomainRevs(prev: DomainRevs, effects: PendingEventEffects): DomainRevs {
  const anyChange =
    effects.overview || effects.inbox || effects.tasks || effects.releases
    || effects.deployments || effects.environments || effects.incidents
    || effects.operations || effects.deliveries || effects.mergeQueue
    || effects.project || effects.actions || effects.bindingIds.size > 0;
  if (!anyChange) return prev;

  let environmentById = prev.environmentById;
  if (effects.bindingIds.size > 0) {
    environmentById = { ...prev.environmentById };
    for (const bid of effects.bindingIds) {
      environmentById[bid] = (environmentById[bid] ?? 0) + 1;
    }
  }

  return {
    overview: prev.overview + (effects.overview ? 1 : 0),
    tasks: prev.tasks + (effects.tasks ? 1 : 0),
    inbox: prev.inbox + (effects.inbox ? 1 : 0),
    releases: prev.releases + (effects.releases ? 1 : 0),
    deployments: prev.deployments + (effects.deployments ? 1 : 0),
    environments: prev.environments + (effects.environments ? 1 : 0),
    environmentById,
    incidents: prev.incidents + (effects.incidents ? 1 : 0),
    operations: prev.operations + (effects.operations ? 1 : 0),
    deliveries: prev.deliveries + (effects.deliveries ? 1 : 0),
    mergeQueue: prev.mergeQueue + (effects.mergeQueue ? 1 : 0),
    project: prev.project + (effects.project ? 1 : 0),
    actions: prev.actions + (effects.actions ? 1 : 0),
  };
}

export function bumpAllDomainRevs(prev: DomainRevs, bindingIds: Iterable<string> = []): DomainRevs {
  const environmentById = { ...prev.environmentById };
  for (const bid of bindingIds) {
    environmentById[bid] = (environmentById[bid] ?? 0) + 1;
  }
  for (const bid of Object.keys(environmentById)) {
    environmentById[bid] = (environmentById[bid] ?? 0) + 1;
  }
  return {
    overview: prev.overview + 1,
    tasks: prev.tasks + 1,
    inbox: prev.inbox + 1,
    releases: prev.releases + 1,
    deployments: prev.deployments + 1,
    environments: prev.environments + 1,
    environmentById,
    incidents: prev.incidents + 1,
    operations: prev.operations + 1,
    deliveries: prev.deliveries + 1,
    mergeQueue: prev.mergeQueue + 1,
    project: prev.project + 1,
    actions: prev.actions + 1,
  };
}

export function applyRouteDomainBumps(prev: DomainRevs, route: string): DomainRevs {
  const path = route.split("?")[0];
  const effects = createEmptyEffects();
  effects.overview = true;
  effects.inbox = true;
  effects.operations = true;

  if (path.includes("/incidents/") || path.includes("/restarts") || path.includes("/notification-policy")) {
    effects.incidents = true;
    effects.deliveries = true;
  }
  if (path.includes("/merge-queue") || path.includes("/pushes") || path.includes("/push-config")) {
    effects.mergeQueue = true;
    effects.deliveries = true;
  }
  if (path.includes("/github-actions")) effects.actions = true;
  if (
    path.includes("/tasks/") || path.includes("/project-tasks") || path.includes("/reference-tasks")
    || path.includes("/tasks") || path.includes("/workspaces/")
    || path.includes("/preview-environments/") || path.includes("/human-tests")
    || path.includes("/agent-sessions") || path.includes("/agent-runs") || path.includes("/rework")
    || path.includes("/builds")
    || (path.includes("/incidents/") && path.includes("/repair"))
  ) {
    effects.tasks = true;
    effects.deliveries = true;
  }
  if (
    path.includes("/releases") || path.includes("/release-validations")
    || path.includes("/source-acceptances") || path.includes("/builds")
  ) {
    effects.releases = true;
    effects.deliveries = true;
  }
  if (
    path.includes("/environments") || path.includes("/deployment-plans")
    || path.includes("/deliveries") || path.includes("/config-preview")
    || path.includes("/prepare-deployment") || path.includes("/rollbacks") || path.includes("/restarts")
    || path.includes("/backups") || path.includes("/restores") || path.includes("/probes")
    || path.includes("/notification-channels") || path.includes("/notification-policy")
    || path.includes("/targets") || path.includes("/maintenance")
    || path.includes("/registry-credentials")
  ) {
    effects.deployments = true;
    effects.environments = true;
    effects.deliveries = true;
  }
  if (
    path.includes("/repositories") || path.includes("/source-revisions") || path.includes("/source-acceptances")
    || path.includes("/deployment-analyses") || path.includes("/deployment-requirements")
    || path.includes("/automation") || path.includes("/role-bindings")
    || /^\/api\/projects\/[^/]+$/.test(path)
  ) {
    effects.project = true;
  }

  const envMatch = /\/environments\/([^/]+)/.exec(path);
  if (envMatch) {
    effects.bindingIds.add(decodeURIComponent(envMatch[1]));
  }

  return applyEffectsToDomainRevs(prev, effects);
}

export function diffChangedBindings(
  prev: readonly ProjectEnvironmentRef[],
  next: readonly ProjectEnvironmentRef[],
): string[] {
  const serialize = (item: ProjectEnvironmentRef) => [
    item.environment_id,
    item.target_id ?? "",
    item.revision ?? 0,
    item.digest,
    item.live_release_id ?? "",
    item.active_operation_id ?? "",
    item.active_delivery_id ?? "",
    item.confirmed_delivery_id ?? "",
    item.version_status ?? "",
    item.observation_status ?? "",
  ].join("|");

  const before = new Map(prev.map(item => [item.binding_id, serialize(item)]));
  const after = new Map(next.map(item => [item.binding_id, serialize(item)]));
  const all = new Set([...before.keys(), ...after.keys()]);
  const changed: string[] = [];
  for (const id of all) {
    if (before.get(id) !== after.get(id)) changed.push(id);
  }
  return changed;
}

export function isDeleteEvent(event: SyncEvent): boolean {
  return event.event_type.endsWith(".deleted");
}
