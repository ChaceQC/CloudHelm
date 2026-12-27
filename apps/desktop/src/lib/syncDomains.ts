import type { ProjectEnvironmentRef, SyncDomain, SyncEvent } from "../types";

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

type DomainEffectKey = Exclude<keyof PendingEventEffects, "bindingIds">;

const SYNC_DOMAIN_TO_EFFECT_KEY: Record<SyncDomain, DomainEffectKey> = {
  overview: "overview",
  inbox: "inbox",
  tasks: "tasks",
  merge_queue: "mergeQueue",
  releases: "releases",
  deployments: "deployments",
  environments: "environments",
  incidents: "incidents",
  operations: "operations",
  deliveries: "deliveries",
  project: "project",
  actions: "actions",
};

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

function recordDomainsAndBindings(
  target: PendingEventEffects,
  domains?: readonly string[] | null,
  bindingIds?: readonly string[] | null,
): void {
  if (Array.isArray(domains)) {
    for (const raw of domains) {
      const key = SYNC_DOMAIN_TO_EFFECT_KEY[raw as SyncDomain];
      if (key) {
        target[key] = true;
      }
    }
  }
  if (Array.isArray(bindingIds)) {
    for (const raw of bindingIds) {
      const trimmed = typeof raw === "string" ? raw.trim() : "";
      if (trimmed) {
        target.bindingIds.add(trimmed);
        target.environments = true;
      }
    }
  }
}

/**
 * 直接依据后端同步事件下发的 `affected_domains` 与 `affected_binding_ids` 收集需要刷新的查询域。
 */
export function collectEventEffects(
  target: PendingEventEffects,
  batchEvents: readonly SyncEvent[],
  environments: readonly ProjectEnvironmentRef[] = [],
): void {
  const envByOp = new Map<string, string>();
  for (const env of environments) {
    if (env.active_operation_id) envByOp.set(env.active_operation_id, env.binding_id);
  }

  for (const ev of batchEvents) {
    recordDomainsAndBindings(target, ev.affected_domains, ev.affected_binding_ids);
    if (
      ev.affected_domains?.includes("environments")
      && (!ev.affected_binding_ids || ev.affected_binding_ids.length === 0)
    ) {
      const matchedBinding = envByOp.get(ev.aggregate_id);
      if (matchedBinding) {
        target.bindingIds.add(matchedBinding);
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

/**
 * 根据后端写命令响应头返回的受影响同步域与环境绑定 ID 精准递增对应域版本；
 * 若无受影响域（例如无领域事件写入），保持原状态不乱全刷。
 */
export function applyReceiptDomainEffects(
  prev: DomainRevs,
  affectedDomains?: readonly string[],
  affectedBindingIds?: readonly string[],
): DomainRevs {
  const effects = createEmptyEffects();
  recordDomainsAndBindings(effects, affectedDomains, affectedBindingIds);
  return applyEffectsToDomainRevs(prev, effects);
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
