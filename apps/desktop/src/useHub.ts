import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useCallback, useEffect, useRef, useState } from "react";
import { codeOf, HubError, objectPath, postRead as apiPostRead, read, request, sessionChanged, submitSecret as apiSubmitSecret, taskPath } from "./api";
import type {
  CommandReceipt, Connected, Connection, DeliverySummaryItem, HubRequest, Identity,
  PendingCommand, Project, ProjectInbox, Reply, Snapshot, StackHealthView, SyncEvent, SyncNotice, Task,
} from "./types";

import { ACTION_META } from "./lib/status";

interface AckEntry { key: string; generation: string; epoch: number; kind: "receipt" | "rejection" }
export interface ReceiptEntry { receipt: CommandReceipt; route: string; method?: string; recordedAt: string }
export interface CommandFeedback {
  receipt: CommandReceipt;
  route: string;
  method: string;
  suppressErrorToast?: boolean;
  seq: number;
}
export interface CommandOptions {
  lockKey?: string;
  suppressErrorToast?: boolean;
}
export interface CommandOutcome { ok: boolean; receipt?: CommandReceipt; error?: string }
export interface DomainRevs {
  delivery: number;
  incidents: number;
  mergeQueue: number;
  tasks: number;
  environments: Record<string, number>;
  project: number;
  actions: number;
}

interface TaskChange { cursor: number; version: number }
interface SyncScope {
  projectId: string; streamId: string; permissionRevision: number;
  consumedCursor: number; subscriptionId: string; live: boolean;
  taskChanges: Map<string, TaskChange>; runVersions: Map<string, number>;
}
const EVENT_LIMIT = 100;
const RECEIPT_HISTORY_LIMIT = 20;

const INITIAL_DOMAIN_REVS: DomainRevs = {
  delivery: 0,
  incidents: 0,
  mergeQueue: 0,
  tasks: 0,
  environments: {},
  project: 0,
  actions: 0,
};

const TASK_AGGREGATE_KINDS = new Set([
  "task", "agent_run", "workspace", "workspace_development_environment",
  "candidate", "verification", "product_check", "human_test", "human_test_session",
  "preview", "preview_authorization", "rework_issue", "build", "resource_reservation",
]);
const MERGE_AGGREGATE_KINDS = new Set(["integration", "git_push", "git_push_config"]);
const DELIVERY_AGGREGATE_KINDS = new Set([
  "delivery", "delivery_config", "deployment", "deployment_plan", "build",
  "release", "release_validation", "source_acceptance", "config_todo",
  "artifact_runtime", "maintenance", "environment_restart", "environment_backup", "environment_restore", "probe-policy",
]);
const INCIDENT_AGGREGATE_KINDS = new Set([
  "incident", "incident_investigation", "incident_repair", "incident_restart", "incident_response",
  "environment_restart", "emergency_budget", "emergency_priority", "probe-policy", "notification_policy",
]);
const PROJECT_AGGREGATE_KINDS = new Set([
  "project", "repository", "source_revision", "source_acceptance", "deployment_analysis",
]);
const ENV_RELATED_KINDS = new Set([
  "delivery", "delivery_config", "deployment", "deployment_plan",
  "environment_restart", "environment_backup", "environment_restore", "environment_authorization", "probe-policy",
  "incident", "incident_repair", "incident_restart",
]);

function bindingIdOfObject(item: DeliverySummaryItem): string | null {
  if (item.kind === "environment") return item.object_id;
  return item.binding_id ?? null;
}

function summarizeBindings(objects: DeliverySummaryItem[]): Map<string, string> {
  const grouped = new Map<string, string[]>();
  for (const item of objects) {
    const bindingId = bindingIdOfObject(item);
    if (!bindingId) continue;
    const list = grouped.get(bindingId) ?? [];
    list.push(`${item.kind}:${item.object_id}:${item.digest}:${item.revision}:${item.approved}:${item.status ?? ""}:${item.operation_id ?? ""}`);
    grouped.set(bindingId, list);
  }
  const out = new Map<string, string>();
  for (const [bindingId, entries] of grouped) {
    entries.sort();
    out.set(bindingId, entries.join("|"));
  }
  return out;
}

function diffChangedBindings(prev: DeliverySummaryItem[], next: DeliverySummaryItem[]): string[] {
  const before = summarizeBindings(prev);
  const after = summarizeBindings(next);
  const all = new Set([...before.keys(), ...after.keys()]);
  const changed: string[] = [];
  for (const id of all) {
    if (before.get(id) !== after.get(id)) changed.push(id);
  }
  return changed;
}

function applyEventDomainBumps(
  previous: DomainRevs,
  batchEvents: SyncEvent[],
  objects: DeliverySummaryItem[],
): DomainRevs {
  let delivery = previous.delivery;
  let incidents = previous.incidents;
  let mergeQueue = previous.mergeQueue;
  let tasks = previous.tasks;
  let project = previous.project;
  let actions = previous.actions;
  let environments = previous.environments;
  let envCopied = false;

  let bumpDelivery = false;
  let bumpIncidents = false;
  let bumpMergeQueue = false;
  let bumpTasks = false;
  let bumpProject = false;
  let bumpActions = false;
  const touchedBindings = new Set<string>();

  for (const ev of batchEvents) {
    const kind = ev.aggregate_kind;
    if (TASK_AGGREGATE_KINDS.has(kind)) bumpTasks = true;
    if (MERGE_AGGREGATE_KINDS.has(kind)) bumpMergeQueue = true;
    if (DELIVERY_AGGREGATE_KINDS.has(kind)) bumpDelivery = true;
    if (INCIDENT_AGGREGATE_KINDS.has(kind)) bumpIncidents = true;
    if (PROJECT_AGGREGATE_KINDS.has(kind)) bumpProject = true;
    if (kind === "github_actions") bumpActions = true;

    if (ENV_RELATED_KINDS.has(kind)) {
      let matched = false;
      for (const obj of objects) {
        if (obj.object_id === ev.aggregate_id || obj.operation_id === ev.aggregate_id || obj.binding_id === ev.aggregate_id) {
          const bid = bindingIdOfObject(obj);
          if (bid) {
            touchedBindings.add(bid);
            matched = true;
          }
        }
      }
      if (!matched && (kind === "delivery_config" || kind === "probe-policy" || kind === "environment_restart" || kind === "environment_backup" || kind === "environment_restore")) {
        touchedBindings.add(ev.aggregate_id);
      }
    }
  }

  if (bumpDelivery) delivery += 1;
  if (bumpIncidents) incidents += 1;
  if (bumpMergeQueue) mergeQueue += 1;
  if (bumpTasks) tasks += 1;
  if (bumpProject) project += 1;
  if (bumpActions) actions += 1;

  for (const bid of touchedBindings) {
    if (!envCopied) {
      environments = { ...environments };
      envCopied = true;
    }
    environments[bid] = (environments[bid] ?? 0) + 1;
  }

  if (!bumpDelivery && !bumpIncidents && !bumpMergeQueue && !bumpTasks && !bumpProject && !bumpActions && !envCopied) {
    return previous;
  }
  return { delivery, incidents, mergeQueue, tasks, environments, project, actions };
}

function applyRouteDomainBumps(previous: DomainRevs, route: string): DomainRevs {
  const path = route.split("?")[0];
  let delivery = previous.delivery;
  let incidents = previous.incidents;
  let mergeQueue = previous.mergeQueue;
  let tasks = previous.tasks;
  let project = previous.project;
  let actions = previous.actions;
  let environments = previous.environments;

  if (path.includes("/incidents/") || path.includes("/restarts") || path.includes("/notification-policy")) {
    incidents += 1;
  }
  if (path.includes("/merge-queue") || path.includes("/pushes") || path.includes("/push-config")) mergeQueue += 1;
  if (path.includes("/github-actions")) actions += 1;
  if (
    path.includes("/tasks/") || path.includes("/project-tasks") || path.includes("/workspaces/")
    || path.includes("/preview-environments/") || path.includes("/human-tests")
    || path.includes("/agent-sessions") || path.includes("/agent-runs") || path.includes("/rework")
    || path.includes("/builds")
    || (path.includes("/incidents/") && path.includes("/repair"))
  ) {
    tasks += 1;
  }
  if (
    path.includes("/environments") || path.includes("/deployment-plans") || path.includes("/releases")
    || path.includes("/release-validations") || path.includes("/source-acceptances") || path.includes("/builds")
    || path.includes("/deliveries") || path.includes("/config-preview")
    || path.includes("/prepare-deployment") || path.includes("/rollbacks") || path.includes("/restarts")
    || path.includes("/backups") || path.includes("/restores") || path.includes("/probes")
    || path.includes("/notification-channels") || path.includes("/notification-policy")
    || path.includes("/targets") || path.includes("/remote-targets")
    || path.includes("/maintenance") || path.includes("/registry-credentials")
  ) {
    delivery += 1;
  }
  if (
    path.includes("/repositories") || path.includes("/source-revisions") || path.includes("/source-acceptances")
    || path.includes("/deployment-analyses") || path.includes("/deployment-requirements")
    || path.includes("/automation") || path.includes("/members") || path.includes("/role-bindings")
    || /^\/api\/projects\/[^/]+$/.test(path)
  ) {
    project += 1;
  }

  const envMatch = /\/environments\/([^/]+)/.exec(path);
  if (envMatch) {
    const bindingId = decodeURIComponent(envMatch[1]);
    environments = { ...environments, [bindingId]: (environments[bindingId] ?? 0) + 1 };
  }

  return { delivery, incidents, mergeQueue, tasks, environments, project, actions };
}

export function useHub() {
  const [identity, setIdentity] = useState<Identity | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectsNextCursor, setProjectsNextCursor] = useState<string | null>(null);
  const [loadingMoreProjects, setLoadingMoreProjects] = useState(false);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [inbox, setInbox] = useState<ProjectInbox | null>(null);
  const [inboxError, setInboxError] = useState("");
  const [taskViews, setTaskViews] = useState(() => new Map<string, { cursor: number; task: Task }>());
  const [connection, setConnection] = useState<Connection>("disconnected");
  const [error, setError] = useState("");
  const [events, setEvents] = useState<SyncEvent[]>([]);
  const [lastFeedback, setLastFeedback] = useState<CommandFeedback | null>(null);
  const [ackQueue, setAckQueue] = useState<AckEntry[]>([]);
  const [receiptHistory, setReceiptHistory] = useState<ReceiptEntry[]>([]);
  const [pending, setPending] = useState<PendingCommand[]>([]);
  const [stackHealth, setStackHealth] = useState<StackHealthView | null>(null);
  const [inFlightKeys, setInFlightKeys] = useState<ReadonlySet<string>>(() => new Set());
  const [domainRevs, setDomainRevs] = useState<DomainRevs>(INITIAL_DOMAIN_REVS);
  const [renderedGeneration, setRenderedGeneration] = useState<string | null>(null);
  const [previewRevision, setPreviewRevision] = useState(0);

  const project = useRef("");
  const revision = useRef(0);
  const epoch = useRef(0);
  const active = useRef<string | null>(null);
  const inFlightRef = useRef(new Set<string>());
  const feedbackSeqRef = useRef(0);
  const hubTimeOriginRef = useRef<number | null>(null);
  const snapshotRef = useRef<Snapshot | null>(null);
  snapshotRef.current = snapshot;
  const pendingRef = useRef<PendingCommand[]>([]);
  pendingRef.current = pending;
  const transitions = useRef<Promise<void>>(Promise.resolve());
  const subscriptions = useRef<Promise<void>>(Promise.resolve());
  const snapshotFlights = useRef(new Map<string, { trailingRevision?: number; trailingManual?: boolean }>());
  const inboxFlights = useRef(new Map<string, { trailingRevision?: number }>());
  const inboxTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const scope = useRef<SyncScope | null>(null);
  const snapshotReady = useRef(false);
  const previewEpoch = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const receiver = useRef<(notice: SyncNotice) => void>(() => {});

  const matches = (generation: string, expected: number) =>
    active.current === generation && epoch.current === expected;

  const now = useCallback(
    () => (hubTimeOriginRef.current === null ? Date.now() : hubTimeOriginRef.current + performance.now()),
    [],
  );

  const syncClock = (capturedAt: string, sentAt: number) => {
    const capturedMs = Date.parse(capturedAt);
    if (!Number.isFinite(capturedMs)) throw new HubError("api_schema_not_supported");
    // 用请求往返中点估算服务端取时点，后续走单调时钟。
    hubTimeOriginRef.current = capturedMs - (sentAt + performance.now()) / 2;
  };

  const closePreviews = () => {
    ++previewEpoch.current;
    void invoke("preview_close_all").catch(() => {});
    setPreviewRevision(previewEpoch.current);
  };

  const clearInFlight = () => {
    inFlightRef.current.clear();
    setInFlightKeys(new Set());
  };

  const clearScope = () => {
    ++revision.current;
    clearTimeout(timer.current);
    clearTimeout(inboxTimer.current);
    scope.current = null;
    snapshotReady.current = false;
    hubTimeOriginRef.current = null;
    void invoke("hub_unsubscribe_agent_run", { subscriptionId: null }).catch(() => {});
    void invoke("hub_unsubscribe_service_logs", { subscriptionId: null }).catch(() => {});
    void invoke("deployed_app_close_all").catch(() => {});
    closePreviews();
    setSnapshot(null);
    setInbox(null);
    setInboxError("");
    setTaskViews(new Map());
    setEvents([]);
    setLastFeedback(null);
    setAckQueue([]);
    setReceiptHistory([]);
    setDomainRevs(INITIAL_DOMAIN_REVS);
  };

  const denied = (reason: unknown) => {
    if (reason instanceof HubError && (reason.status === 401 || reason.code === "access_revoked")) {
      ++epoch.current;
      active.current = null;
      clearInFlight();
      setRenderedGeneration(null);
      clearScope();
      setProjects([]);
      setProjectsNextCursor(null);
      setLoadingMoreProjects(false);
      setPending([]);
      setStackHealth(null);
      setConnection("revoked");
      return true;
    }
    return false;
  };

  const transition = (forget: boolean) => {
    const next = transitions.current.then(() => invoke<string>("hub_transition", { forget }));
    transitions.current = next.then(() => {}, () => {});
    return next;
  };

  const loadPending = async (generation: string, expected: number) => {
    const original = await invoke<HubRequest[]>("hub_pending", { generation });
    if (!matches(generation, expected)) throw new HubError("session_changed");
    const commands = original.map(item => ({ ...item, generation }));
    setPending(commands);
    return commands;
  };

  const retrySync = (generation: string) => {
    setConnection("offline");
    clearTimeout(timer.current);
    timer.current = setTimeout(() => { void refresh(project.current, generation); }, 4000);
  };

  const subscribe = (value: SyncScope, generation: string) => {
    subscriptions.current = subscriptions.current.then(async () => {
      if (scope.current !== value || value.subscriptionId) return;
      const id = crypto.randomUUID();
      value.subscriptionId = id;
      await invoke("hub_subscribe", {
        projectId: value.projectId,
        streamId: value.streamId,
        after: value.consumedCursor,
        permissionRevision: value.permissionRevision,
        subscriptionId: id,
        generation,
      }).catch(reason => {
        if (scope.current !== value || value.subscriptionId !== id) return;
        value.subscriptionId = "";
        value.live = false;
        setError(codeOf(reason));
        retrySync(generation);
      });
    });
  };

  const refreshInbox = async (id = project.current, generation = renderedGeneration) => {
    const expected = epoch.current;
    if (!id || id !== project.current || !generation || !matches(generation, expected)) return;
    const key = JSON.stringify([generation, id]);
    const inFlight = inboxFlights.current.get(key);
    if (inFlight) { inFlight.trailingRevision = revision.current; return; }
    const flight: { trailingRevision?: number } = {};
    inboxFlights.current.set(key, flight);
    const sequence = revision.current;
    const selected = () => matches(generation, expected) && id === project.current;
    const applies = () => selected() && sequence === revision.current;
    try {
      const sentAt = performance.now();
      const next = await read<ProjectInbox>(generation, objectPath(id, "inbox", "").replace(/\/$/, ""));
      if (!applies()) return;
      syncClock(next.captured_at, sentAt);
      setInbox(next);
      setInboxError("");
    } catch (reason) {
      if (!applies()) return;
      if (denied(reason)) return;
      setInboxError(codeOf(reason));
    } finally {
      inboxFlights.current.delete(key);
      if (flight.trailingRevision === revision.current && selected()) void refreshInbox(id, generation);
    }
  };

  const scheduleInboxRefresh = (id: string, generation: string) => {
    clearTimeout(inboxTimer.current);
    inboxTimer.current = setTimeout(() => { void refreshInbox(id, generation); }, 250);
  };

  const refresh = async (
    id = project.current,
    generation = renderedGeneration,
    options?: { manual?: boolean },
  ) => {
    const expected = epoch.current;
    if (!id || id !== project.current || !generation || !matches(generation, expected)) return;
    const key = JSON.stringify([generation, id]);
    const inFlight = snapshotFlights.current.get(key);
    if (inFlight) {
      inFlight.trailingRevision = revision.current;
      if (options?.manual) inFlight.trailingManual = true;
      return;
    }
    const flight: { trailingRevision?: number; trailingManual?: boolean } = {};
    snapshotFlights.current.set(key, flight);
    const sequence = revision.current;
    const selected = () => matches(generation, expected) && id === project.current;
    const applies = () => selected() && sequence === revision.current;
    clearTimeout(timer.current);
    snapshotReady.current = false;
    if (!scope.current?.live && !snapshotRef.current) setConnection("syncing");
    try {
      const sentAt = performance.now();
      const next = await read<Snapshot>(generation, objectPath(id, "snapshot", "").replace(/\/$/, ""));
      if (!applies()) return;
      if (next.schema_revision !== "sync-r1" || next.project.project_id !== id) {
        clearScope();
        setConnection("incompatible");
        return;
      }

      const previousScope = scope.current;
      const streamChanged = Boolean(
        previousScope && (
          next.stream_id !== previousScope.streamId
          || next.project.permission_revision !== previousScope.permissionRevision
        ),
      );
      if (streamChanged) {
        // 静默重建流订阅并原地覆盖快照，不清屏、不重置用户正在编辑的状态。
        scope.current = null;
      }

      syncClock(next.captured_at, sentAt);
      const value = (scope.current ??= {
        projectId: id,
        streamId: next.stream_id,
        permissionRevision: next.project.permission_revision,
        consumedCursor: next.cursor,
        subscriptionId: "",
        live: false,
        taskChanges: new Map(),
        runVersions: new Map(),
      });
      value.taskChanges = new Map(next.tasks.map(task => {
        const newer = value.taskChanges.get(task.task_id);
        return [task.task_id, newer && newer.cursor > next.cursor ? newer : { cursor: next.cursor, version: task.version }];
      }));
      clearTimeout(timer.current);
      snapshotReady.current = true;

      const prevSnap = snapshotRef.current;
      const changedBindings = prevSnap && prevSnap.project.project_id === id
        ? diffChangedBindings(prevSnap.objects, next.objects)
        : [];

      setTaskViews(previous => new Map([...previous].filter(([, item]) => item.cursor > next.cursor)));
      setSnapshot(next);
      setError("");
      setProjects(previous => previous.map(item =>
        item.project_id === next.project.project_id ? next.project : item,
      ));

      if (options?.manual || streamChanged) {
        setDomainRevs(prev => {
          const nextEnvs = { ...prev.environments };
          for (const obj of next.objects) {
            const bid = bindingIdOfObject(obj);
            if (bid) nextEnvs[bid] = (nextEnvs[bid] ?? 0) + 1;
          }
          for (const bid of Object.keys(nextEnvs)) {
            if (!changedBindings.includes(bid) && options?.manual) {
              nextEnvs[bid] = (nextEnvs[bid] ?? 0) + 1;
            }
          }
          return {
            delivery: prev.delivery + 1,
            incidents: prev.incidents + 1,
            mergeQueue: prev.mergeQueue + 1,
            tasks: prev.tasks + 1,
            environments: nextEnvs,
            project: prev.project + 1,
            actions: prev.actions + 1,
          };
        });
      } else if (changedBindings.length > 0) {
        setDomainRevs(prev => {
          const nextEnvs = { ...prev.environments };
          for (const bid of changedBindings) nextEnvs[bid] = (nextEnvs[bid] ?? 0) + 1;
          return { ...prev, environments: nextEnvs };
        });
      }

      void refreshInbox(id, generation);
      if (value.live) setConnection("live");
      if (!value.subscriptionId) subscribe(value, generation);
    } catch (reason) {
      if (!applies()) return;
      const code = codeOf(reason);
      setError(code);
      if (denied(reason)) return;
      if (code === "api_schema_not_supported") { clearScope(); setConnection("incompatible"); return; }
      retrySync(generation);
    } finally {
      snapshotFlights.current.delete(key);
      if (flight.trailingRevision === revision.current && selected()) {
        void refresh(id, generation, flight.trailingManual ? { manual: true } : undefined);
      }
    }
  };

  const refreshTask = async (value: SyncScope, generation: string, id: string, change: TaskChange) => {
    const current = () => scope.current === value && value.taskChanges.get(id) === change;
    try {
      const task = await read<Task>(generation, taskPath(id));
      if (!current()) return;
      if (task.task_id !== id || task.project_id !== value.projectId || task.version < change.version) {
        void refresh(value.projectId, generation);
        return;
      }
      change.version = task.version;
      setTaskViews(previous => new Map(previous).set(id, { cursor: change.cursor, task }));
    } catch (reason) {
      if (current() && !denied(reason)) void refresh(value.projectId, generation);
    }
  };

  receiver.current = notice => {
    const value = scope.current;
    const generation = active.current;
    if (!value || notice.subscription_id !== value.subscriptionId || !generation) return;
    if (notice.kind === "batch") {
      const batch = notice.data;
      if (!batch || batch.schema_revision !== "sync-r1" || batch.stream_id !== value.streamId
          || !Number.isSafeInteger(batch.cursor) || batch.cursor < value.consumedCursor
          || !Array.isArray(batch.events) || batch.events.length > 32 || batch.events.some((e, i) =>
            e.project_id !== value.projectId || e.cursor !== value.consumedCursor + i + 1
            || !Number.isSafeInteger(e.aggregate_version) || e.aggregate_version < 0)
          || batch.cursor !== (batch.events.at(-1)?.cursor ?? value.consumedCursor)) {
        // 游标断层时静默重置流并后台拉新快照，不闪白屏。
        scope.current = null;
        snapshotReady.current = false;
        void refresh(value.projectId, generation);
        return;
      }
      value.consumedCursor = batch.cursor;
      value.live = true;
      if (batch.events.some(event => event.event_type === "preview.revocation_requested"
          || event.event_type === "preview.stop_requested")) closePreviews();
      const changedTasks = new Map<string, TaskChange>();
      const deletedTasks: string[] = [];
      let needsSnapshot = false;
      const recent = batch.events.filter(event => {
        const id = event.aggregate_id;
        if (event.aggregate_kind === "agent_run") {
          if ((value.runVersions.get(id) ?? -1) >= event.aggregate_version) return false;
          value.runVersions.delete(id);
          value.runVersions.set(id, event.aggregate_version);
          if (value.runVersions.size > EVENT_LIMIT) value.runVersions.delete(value.runVersions.keys().next().value!);
          return true;
        }
        if (event.aggregate_kind === "task" && event.event_type === "task.deleted") {
          value.taskChanges.delete(id);
          changedTasks.delete(id);
          deletedTasks.push(id);
          needsSnapshot = true;
          return true;
        }
        const queued = event.event_type === "task.agent_run_queued" && event.schema_version === "task-agent-event-r1";
        const sessionDeleted = event.event_type === "task.agent_session_deleted"
          && event.schema_version === "agent-session-event-r1";
        const task = value.taskChanges.get(id);
        if (event.aggregate_kind === "task" && task && (queued || sessionDeleted || event.schema_version === "task-event-r1"
            || event.schema_version === "work-item-accepted-event-r1"
            || event.schema_version === "workspace-handoff-input-r1"
            || (event.schema_version === "verification-r2" && event.event_type === "verification.accepted"))) {
          if (queued || sessionDeleted || event.aggregate_version > task.version) {
            const change = { cursor: event.cursor, version: Math.max(task.version, event.aggregate_version) };
            value.taskChanges.set(id, change);
            changedTasks.set(id, change);
          }
        } else {
          needsSnapshot = true;
        }
        return true;
      }).reverse();

      if (deletedTasks.length) {
        setTaskViews(previous => {
          const next = new Map(previous);
          for (const taskId of deletedTasks) next.delete(taskId);
          return next;
        });
      }
      if (recent.length) {
        setEvents(previous => [...recent, ...previous].slice(0, EVENT_LIMIT));
        const currentObjects = snapshotRef.current?.objects ?? [];
        setDomainRevs(prev => applyEventDomainBumps(prev, batch.events, currentObjects));
      }
      if (needsSnapshot) {
        void refresh(value.projectId, generation);
      } else {
        for (const [id, change] of changedTasks) void refreshTask(value, generation, id, change);
        scheduleInboxRefresh(value.projectId, generation);
        if (snapshotReady.current) setConnection("live");
      }
    } else if (notice.kind === "access_revoked") {
      denied(new HubError("access_revoked", 403));
    } else if (notice.kind === "incompatible") {
      clearScope();
      setConnection("incompatible");
    } else if (notice.kind === "reset") {
      // 收到服务端 reset 时静默重拉快照并原地覆盖，避免闪烁清屏。
      scope.current = null;
      snapshotReady.current = false;
      void refresh(value.projectId, generation);
    } else {
      value.subscriptionId = "";
      if (notice.kind === "end") subscribe(value, generation);
      else { value.live = false; retrySync(generation); }
    }
  };

  useEffect(() => {
    let cancelled = false;
    let unlisten: (() => void) | undefined;
    void listen<SyncNotice>("hub-sync", e => receiver.current(e.payload)).then(stop => {
      if (cancelled) stop(); else unlisten = stop;
    }).catch(() => setError("请使用 Windows Desktop 原生程序连接 Hub"));
    return () => { cancelled = true; unlisten?.(); clearTimeout(timer.current); clearTimeout(inboxTimer.current); };
  }, []);

  // 所有已渲染回执和前置拒绝都在渲染后逐条确认落盘，并发请求不会漏 ack。
  useEffect(() => {
    if (ackQueue.length === 0) return;
    const batch = ackQueue;
    setAckQueue([]);
    for (const item of batch) {
      if (!matches(item.generation, item.epoch)) continue;
      void invoke("hub_ack", { generation: item.generation, key: item.key }).then(() => {
        if (matches(item.generation, item.epoch)) {
          setPending(previous => previous.filter(p => p.idempotency_key !== item.key));
        }
      }).catch(reason => {
        if (matches(item.generation, item.epoch)) {
          setError(codeOf(reason) + (item.kind === "rejection" ? " · 拒绝记录保留在本机" : " · 结果记录保留在本机"));
        }
      });
    }
  }, [ackQueue]);

  const refreshStackHealth = async (generation = renderedGeneration) => {
    const expected = epoch.current;
    if (!generation || !matches(generation, expected)) return null;
    try {
      const value = await read<StackHealthView>(generation, "/api/health/stack");
      if (!matches(generation, expected)) return null;
      setStackHealth(value);
      return value;
    } catch (reason) {
      if (matches(generation, expected)) denied(reason);
      return null;
    }
  };

  useEffect(() => {
    if (!renderedGeneration || !identity) return;
    const id = setInterval(() => { void refreshStackHealth(renderedGeneration); }, 30_000);
    return () => clearInterval(id);
  }, [renderedGeneration, identity]);

  useEffect(() => {
    if (!renderedGeneration || !identity || connection !== "live" || !snapshot) return;
    const id = setInterval(() => {
      void refreshInbox(snapshot.project.project_id, renderedGeneration);
    }, 20_000);
    return () => clearInterval(id);
  }, [renderedGeneration, identity, connection, snapshot?.project.project_id]);

  const reloadProjects = async (selectId?: string, generation = renderedGeneration) => {
    const expected = epoch.current;
    if (!generation || !matches(generation, expected)) return;
    const page = await read<{ items: Project[]; next_cursor: string | null }>(generation, "/api/projects?limit=50");
    if (!matches(generation, expected)) return;
    setProjects(page.items);
    setProjectsNextCursor(page.next_cursor);
    if (selectId) selectProject(selectId, generation);
    else if (!project.current && page.items[0]) selectProject(page.items[0].project_id, generation);
  };

  const selectProject = (id: string, generation = renderedGeneration) => {
    if (!id || !generation || generation !== active.current) return;
    if (id !== project.current) {
      if (project.current) clearScope();
      project.current = id;
    }
    void refresh(id, generation);
  };

  const connect = async (baseUrl: string, importCredential: boolean, devLoopback: boolean) => {
    const expected = ++epoch.current;
    active.current = null;
    clearInFlight();
    setRenderedGeneration(null);
    project.current = "";
    clearScope();
    setIdentity(null);
    setProjects([]);
    setProjectsNextCursor(null);
    setLoadingMoreProjects(false);
    setPending([]);
    setStackHealth(null);
    setError("");
    setConnection("connecting");
    try {
      const generation = await transition(false);
      if (epoch.current !== expected) return;
      const connected = await invoke<Connected>("hub_connect", { generation, baseUrl, importCredential, devLoopback });
      if (epoch.current !== expected || connected.generation !== generation) return;
      active.current = generation;
      setRenderedGeneration(generation);
      setIdentity(connected.identity);
      await loadPending(generation, expected);
      void refreshStackHealth(generation);
      const page = await read<{ items: Project[]; next_cursor: string | null }>(generation, "/api/projects?limit=50");
      if (!matches(generation, expected)) return;
      setProjects(page.items);
      setProjectsNextCursor(page.next_cursor);
      if (page.items[0]) selectProject(page.items[0].project_id, generation);
      else setConnection("live");
    } catch (reason) {
      if (epoch.current !== expected) return;
      setError(codeOf(reason));
      if (!denied(reason)) setConnection("disconnected");
    }
  };

  const loadMoreProjects = async () => {
    const generation = renderedGeneration;
    const expected = epoch.current;
    const cursor = projectsNextCursor;
    if (!generation || !cursor || loadingMoreProjects || !matches(generation, expected)) return;
    setLoadingMoreProjects(true);
    try {
      const page = await read<{ items: Project[]; next_cursor: string | null }>(
        generation, `/api/projects?after=${encodeURIComponent(cursor)}&limit=50`,
      );
      if (!matches(generation, expected)) return;
      setProjects(previous => {
        const seen = new Set(previous.map(item => item.project_id));
        return [...previous, ...page.items.filter(item => !seen.has(item.project_id))];
      });
      setProjectsNextCursor(page.next_cursor);
    } catch (reason) {
      if (matches(generation, expected) && !denied(reason)) setError(codeOf(reason));
    } finally {
      if (matches(generation, expected)) setLoadingMoreProjects(false);
    }
  };

  const disconnect = async (forget = false) => {
    const expected = ++epoch.current;
    active.current = null;
    clearInFlight();
    setRenderedGeneration(null);
    project.current = "";
    clearScope();
    setIdentity(null);
    setProjects([]);
    setProjectsNextCursor(null);
    setLoadingMoreProjects(false);
    setPending([]);
    setStackHealth(null);
    setConnection("disconnected");
    try { await transition(forget); }
    catch (reason) { if (epoch.current === expected) setError(codeOf(reason)); }
  };

  const openPreview = async (environmentId: string, expected: number) => {
    const generation = renderedGeneration;
    if (!generation || generation !== active.current || !scope.current || previewEpoch.current !== expected) {
      throw new HubError("session_changed");
    }
    const label = await invoke<string>("preview_open", { generation, environmentId }).catch(reason => {
      throw previewEpoch.current === expected ? reason : new HubError("session_changed");
    });
    if (previewEpoch.current !== expected) {
      await invoke("preview_close", { label }).catch(() => {});
      throw new HubError("session_changed");
    }
  };

  const query = async <T,>(route: string, isCurrent?: () => boolean): Promise<T> => {
    const generation = renderedGeneration;
    const expected = epoch.current;
    if (!generation) throw new HubError("session_changed");
    const requestProject = project.current;
    const matchesQuery = () => matches(generation, expected)
      && project.current === requestProject && (!isCurrent || isCurrent());
    if (!matchesQuery()) throw new HubError("session_changed");
    try {
      const value = await read<T>(generation, route);
      if (!matchesQuery()) throw new HubError("session_changed");
      return value;
    } catch (reason) {
      if (!matchesQuery()) throw new HubError("session_changed");
      if (!sessionChanged(reason) && (denied(reason) || !isCurrent)) setError(codeOf(reason));
      throw reason;
    }
  };

  const execute = async (
    cmd: HubRequest,
    retry = false,
    owner = renderedGeneration,
    lockKey = `${cmd.method}:${cmd.route}`,
    suppressErrorToast = false,
  ): Promise<CommandOutcome> => {
    const generation = owner;
    const expected = epoch.current;
    const key = cmd.idempotency_key;
    if (!generation || !matches(generation, expected) || !key) {
      return { ok: false, error: "session_changed" };
    }
    if (inFlightRef.current.has(lockKey)) {
      return { ok: false, error: "当前操作正在提交，请稍候" };
    }

    inFlightRef.current.add(lockKey);
    setInFlightKeys(new Set(inFlightRef.current));
    setError("");
    setPending(previous => previous.some(item => item.idempotency_key === key)
      ? previous : [...previous, { ...cmd, generation }]);

    try {
      const result = retry ? await invoke<Reply>("hub_retry", { generation, key }) : await request(generation, cmd);
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      try { await loadPending(generation, expected); }
      catch (reason) {
        if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
        setError(codeOf(reason) + " · 无法读取待确认操作日志");
      }
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };

      if ("rejection" in result) {
        const { rejection } = result;
        if (rejection.status === 403 && rejection.code === "access_revoked") {
          denied(new HubError(rejection.code, rejection.status));
          return { ok: false, error: rejection.code };
        }
        const synthesized: CommandReceipt = {
          command_id: "",
          idempotency_key: rejection.idempotency_key,
          status: rejection.status,
          result: rejection.result,
        };
        setAckQueue(prev => [...prev, { key: rejection.idempotency_key, generation, epoch: expected, kind: "rejection" }]);
        setLastFeedback({
          receipt: synthesized,
          route: cmd.route,
          method: cmd.method,
          suppressErrorToast,
          seq: ++feedbackSeqRef.current,
        });
        setReceiptHistory(previous => [
          {
            receipt: synthesized,
            route: cmd.route,
            method: cmd.method,
            recordedAt: new Date(now()).toISOString(),
          },
          ...previous.filter(item => item.receipt.idempotency_key !== rejection.idempotency_key),
        ].slice(0, RECEIPT_HISTORY_LIMIT));
        return { ok: false, receipt: synthesized, error: rejection.code };
      }

      if (!result.receipt) {
        const code = String(result.body.code ?? "command_unconfirmed");
        if (!denied(new HubError(code, result.status))) setError(`${code} · 操作结果待确认`);
        return { ok: false, error: code };
      }

      const confirmed = result.receipt;
      setAckQueue(prev => [...prev, { key: confirmed.idempotency_key, generation, epoch: expected, kind: "receipt" }]);
      setLastFeedback({
        receipt: confirmed,
        route: cmd.route,
        method: cmd.method,
        suppressErrorToast,
        seq: ++feedbackSeqRef.current,
      });
      setReceiptHistory(previous => [
        { receipt: confirmed, route: cmd.route, method: cmd.method, recordedAt: new Date(now()).toISOString() },
        ...previous.filter(item => item.receipt.idempotency_key !== confirmed.idempotency_key),
      ].slice(0, RECEIPT_HISTORY_LIMIT));

      const body = (confirmed.result.task as Record<string, unknown> | undefined) ?? confirmed.result;
      const rejected = confirmed.status >= 400;
      if (!rejected) {
        setDomainRevs(prev => applyRouteDomainBumps(prev, cmd.route));
        void refresh(project.current, generation);
      }
      return {
        ok: !rejected,
        receipt: confirmed,
        error: rejected ? String(body?.code ?? `HTTP ${confirmed.status}`) : undefined,
      };
    } catch (reason) {
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      let unresolved: boolean | undefined;
      try {
        const commands = await loadPending(generation, expected);
        unresolved = commands.some(item => item.idempotency_key === key);
      } catch {
        if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      }
      if (!matches(generation, expected)) return { ok: false, error: "session_changed" };
      const message = codeOf(reason) + (unresolved === undefined ? " · 无法读取待确认操作日志"
        : unresolved ? " · 操作结果待确认" : "");
      setError(message);
      return { ok: false, error: codeOf(reason) };
    } finally {
      inFlightRef.current.delete(lockKey);
      if (matches(generation, expected)) {
        setInFlightKeys(new Set(inFlightRef.current));
      }
    }
  };

  const command = (
    route: string,
    body: Record<string, unknown>,
    method: "POST" | "PATCH" = "POST",
    options?: CommandOptions,
  ): Promise<CommandOutcome> => {
    if (!renderedGeneration || renderedGeneration !== active.current) {
      return Promise.resolve({ ok: false, error: "session_changed" });
    }
    if (connection !== "live") {
      return Promise.resolve({ ok: false, error: "离线只读状态，重连后恢复写入" });
    }
    const lockKey = options?.lockKey ?? `${method}:${route}`;
    if (inFlightRef.current.has(lockKey)) {
      return Promise.resolve({ ok: false, error: "当前操作正在提交，请稍候" });
    }
    if (pendingRef.current.some(p => p.route === route && p.method === method)) {
      const msg = "该操作有上次未确认的请求，请先核对结果";
      if (!options?.suppressErrorToast) setError(msg);
      return Promise.resolve({ ok: false, error: msg });
    }
    return execute(
      { method, route, body, idempotency_key: crypto.randomUUID() },
      false,
      renderedGeneration,
      lockKey,
      Boolean(options?.suppressErrorToast),
    );
  };

  const postRead = async <T,>(route: string, body: Record<string, unknown>): Promise<T> => {
    const generation = renderedGeneration;
    const expected = epoch.current;
    if (!generation || !matches(generation, expected)) throw new HubError("session_changed");
    try {
      const value = await apiPostRead<T>(generation, route, body);
      if (!matches(generation, expected)) throw new HubError("session_changed");
      return value;
    } catch (reason) {
      if (matches(generation, expected) && !sessionChanged(reason)) denied(reason);
      throw reason;
    }
  };

  const submitSecret = async <T,>(route: string, body: Record<string, unknown>): Promise<T> => {
    const generation = renderedGeneration;
    const expected = epoch.current;
    if (!generation || !matches(generation, expected)) throw new HubError("session_changed");
    if (connection !== "live") throw new HubError("需保持实时连接状态才能写入");
    try {
      const result = await apiSubmitSecret<T>(generation, route, body);
      if (!matches(generation, expected)) throw new HubError("session_changed");
      return result;
    } catch (reason) {
      if (matches(generation, expected) && !sessionChanged(reason)) {
        denied(reason);
      }
      throw reason;
    }
  };

  const tasks = snapshot?.tasks.map(task => {
    const latest = taskViews.get(task.task_id)?.task;
    return latest && latest.version >= task.version ? latest : task;
  }) ?? [];

  const subscribeServiceLogs = async (params: {
    projectId: string;
    bindingId: string;
    service: string;
    tail: number;
    subscriptionId: string;
  }) => {
    const generation = renderedGeneration;
    if (!generation || generation !== active.current) throw new HubError("session_changed");
    return invoke<string>("hub_subscribe_service_logs", {
      generation,
      projectId: params.projectId,
      bindingId: params.bindingId,
      service: params.service,
      tail: params.tail,
      subscriptionId: params.subscriptionId,
    });
  };

  const unsubscribeServiceLogs = (subscriptionId?: string) => {
    void invoke("hub_unsubscribe_service_logs", { subscriptionId: subscriptionId ?? null }).catch(() => {});
  };

  const isBusy = useCallback(
    (lockKey?: string) => (lockKey ? inFlightKeys.has(lockKey) : inFlightKeys.size > 0),
    [inFlightKeys],
  );

  const whyCannot = (action?: string, lockKey?: string): string | undefined => {
    if (connection !== "live") return "需保持实时连接状态才能写入";
    if (lockKey && inFlightKeys.has(lockKey)) return "当前操作正在提交，请等待响应";
    if (!snapshot) return "尚未加载项目快照";
    if (action && !snapshot.available_actions.includes(action)) {
      const label = ACTION_META[action]?.label ?? action;
      return `当前账号没有「${label}」权限`;
    }
    return undefined;
  };

  return {
    identity, projects, projectsNextCursor, loadingMoreProjects, loadMoreProjects, reloadProjects,
    snapshot, inbox, inboxError, tasks, connection, error, events, previewRevision, domainRevs,
    now, stackHealth, refreshStackHealth,
    receipt: lastFeedback?.receipt ?? null,
    lastFeedback,
    receiptHistory,
    pending,
    inFlightKeys,
    isBusy,
    connect, disconnect, selectProject, refresh, refreshInbox, query, postRead, command, submitSecret,
    openPreview, closePreviews, subscribeServiceLogs, unsubscribeServiceLogs,
    generation: renderedGeneration,
    clearError: () => setError(""),
    retry: (original: PendingCommand): Promise<CommandOutcome> => {
      if (connection !== "live") return Promise.resolve({ ok: false, error: "离线只读状态，重连后恢复写入" });
      return execute(original, true, original.generation, `retry:${original.idempotency_key}`);
    },
    writable: connection === "live",
    connectedLive: connection === "live",
    can: (action: string, lockKey?: string) =>
      connection === "live" && (!lockKey || !inFlightKeys.has(lockKey)) && !!snapshot?.available_actions.includes(action),
    whyCannot,
  };
}

export type Hub = ReturnType<typeof useHub>;
