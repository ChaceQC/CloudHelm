import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useEffect, useRef, useState } from "react";
import { codeOf, HubError, objectPath, postRead as apiPostRead, read, request, sessionChanged, submitSecret as apiSubmitSecret, taskPath } from "./api";
import type { CommandReceipt, CommandRejection, Connected, Connection, HubRequest, Identity, PendingCommand, Project, ProjectInbox, Reply, Snapshot, StackHealthView, SyncEvent, SyncNotice, Task } from "./types";

import { ACTION_META } from "./lib/status";

interface DisplayedReceipt { receipt: CommandReceipt; generation: string; epoch: number }
interface DisplayedRejection { rejection: CommandRejection; generation: string; epoch: number }
export interface ReceiptEntry { receipt: CommandReceipt; route: string; recordedAt: string }
export interface CommandOutcome { ok: boolean; receipt?: CommandReceipt; error?: string }
interface TaskChange { cursor: number; version: number }
interface SyncScope {
  projectId: string; streamId: string; permissionRevision: number;
  consumedCursor: number; subscriptionId: string; live: boolean;
  taskChanges: Map<string, TaskChange>; runVersions: Map<string, number>;
}
const EVENT_LIMIT = 100;
const RECEIPT_HISTORY_LIMIT = 20;

export function useHub() {
  const [identity, setIdentity] = useState<Identity | null>(null);
  const [projects, setProjects] = useState<Project[]>([]);
  const [projectsNextCursor, setProjectsNextCursor] = useState<string | null>(null);
  const [loadingMoreProjects, setLoadingMoreProjects] = useState(false);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [hubTimeOrigin, setHubTimeOrigin] = useState<number | null>(null);
  const [inbox, setInbox] = useState<ProjectInbox | null>(null);
  const [inboxError, setInboxError] = useState("");
  const [taskViews, setTaskViews] = useState(() => new Map<string, { cursor: number; task: Task }>());
  const [connection, setConnection] = useState<Connection>("disconnected");
  const [error, setError] = useState("");
  const [events, setEvents] = useState<SyncEvent[]>([]);
  const [displayedReceipt, setDisplayedReceipt] = useState<DisplayedReceipt | null>(null);
  const [displayedRejection, setDisplayedRejection] = useState<DisplayedRejection | null>(null);
  const [receiptHistory, setReceiptHistory] = useState<ReceiptEntry[]>([]);
  const [pending, setPending] = useState<PendingCommand[]>([]);
  const [stackHealth, setStackHealth] = useState<StackHealthView | null>(null);
  const [busy, setBusy] = useState(false);
  const [renderedGeneration, setRenderedGeneration] = useState<string | null>(null);
  const [previewRevision, setPreviewRevision] = useState(0);
  const project = useRef("");
  const revision = useRef(0);
  const epoch = useRef(0);
  const active = useRef<string | null>(null);
  const running = useRef(false);
  const transitions = useRef<Promise<void>>(Promise.resolve());
  const subscriptions = useRef<Promise<void>>(Promise.resolve());
  const snapshotFlights = useRef(new Map<string, { trailingRevision?: number }>());
  const inboxFlights = useRef(new Map<string, { trailingRevision?: number }>());
  const inboxTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const scope = useRef<SyncScope | null>(null);
  const snapshotReady = useRef(false);
  const previewEpoch = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const receiver = useRef<(notice: SyncNotice) => void>(() => {});
  const matches = (generation: string, expected: number) =>
    active.current === generation && epoch.current === expected;
  const now = () => hubTimeOrigin === null ? Date.now() : hubTimeOrigin + performance.now();
  const syncClock = (capturedAt: string, sentAt: number) => {
    const capturedMs = Date.parse(capturedAt);
    if (!Number.isFinite(capturedMs)) throw new HubError("api_schema_not_supported");
    // 用请求往返的中点估算 Hub 取时的时刻，后续只按单调时钟计时。
    setHubTimeOrigin(capturedMs - (sentAt + performance.now()) / 2);
  };
  const closePreviews = () => {
    ++previewEpoch.current;
    void invoke("preview_close_all").catch(() => {});
    setPreviewRevision(previewEpoch.current);
  };

  const clearScope = () => {
    ++revision.current;
    clearTimeout(timer.current);
    clearTimeout(inboxTimer.current);
    scope.current = null;
    snapshotReady.current = false;
    setHubTimeOrigin(null);
    void invoke("hub_unsubscribe_agent_run").catch(() => {});
    void invoke("hub_unsubscribe_service_logs").catch(() => {});
    void invoke("deployed_app_close_all").catch(() => {});
    closePreviews();
    setSnapshot(null); setInbox(null); setInboxError(""); setTaskViews(new Map()); setEvents([]); setDisplayedReceipt(null); setDisplayedRejection(null); setReceiptHistory([]);
  };
  const denied = (reason: unknown) => {
    if (reason instanceof HubError && (reason.status === 401 || reason.code === "access_revoked")) {
      ++epoch.current; active.current = null; running.current = false; setRenderedGeneration(null);
      clearScope(); setBusy(false); setProjects([]); setProjectsNextCursor(null); setLoadingMoreProjects(false); setPending([]); setStackHealth(null); setConnection("revoked");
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
      await invoke("hub_subscribe", { projectId: value.projectId, streamId: value.streamId,
        after: value.consumedCursor, permissionRevision: value.permissionRevision, subscriptionId: id, generation }).catch(reason => {
        if (scope.current !== value || value.subscriptionId !== id) return;
        value.subscriptionId = ""; value.live = false;
        setError(codeOf(reason)); retrySync(generation);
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

  const refresh = async (id = project.current, generation = renderedGeneration) => {
    const expected = epoch.current;
    if (!id || id !== project.current || !generation || !matches(generation, expected)) return;
    // The snapshot route learns the stream and permission revision from its reply.
    const key = JSON.stringify([generation, id]);
    const inFlight = snapshotFlights.current.get(key);
    if (inFlight) { inFlight.trailingRevision = revision.current; return; }
    const flight: { trailingRevision?: number } = {};
    snapshotFlights.current.set(key, flight);
    const sequence = revision.current;
    const selected = () => matches(generation, expected) && id === project.current;
    const applies = () => selected() && sequence === revision.current;
    clearTimeout(timer.current);
    snapshotReady.current = false;
    if (!scope.current?.live) setConnection("syncing");
    try {
      const sentAt = performance.now();
      const next = await read<Snapshot>(generation, objectPath(id, "snapshot", "").replace(/\/$/, ""));
      if (!applies()) return;
      if (next.schema_revision !== "p1-sync-r1" || next.project.project_id !== id) {
        clearScope(); setConnection("incompatible"); return;
      }
      const previous = scope.current;
      if (previous && (next.stream_id !== previous.streamId || next.project.permission_revision !== previous.permissionRevision)) {
        clearScope();
      }
      syncClock(next.captured_at, sentAt);
      // Only a new scope takes its starting cursor from a snapshot.
      const value = (scope.current ??= { projectId: id, streamId: next.stream_id,
        permissionRevision: next.project.permission_revision, consumedCursor: next.cursor, subscriptionId: "", live: false,
        taskChanges: new Map(), runVersions: new Map() });
      value.taskChanges = new Map(next.tasks.map(task => {
        const newer = value.taskChanges.get(task.task_id);
        return [task.task_id, newer && newer.cursor > next.cursor ? newer : { cursor: next.cursor, version: task.version }];
      }));
      clearTimeout(timer.current);
      snapshotReady.current = true;
      setTaskViews(previous => new Map([...previous].filter(([, item]) => item.cursor > next.cursor)));
      setSnapshot(next); setError("");
      setProjects(previous => previous.map(item =>
        item.project_id === next.project.project_id ? next.project : item,
      ));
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
      if (flight.trailingRevision === revision.current && selected()) void refresh(id, generation);
    }
  };

  const refreshTask = async (value: SyncScope, generation: string, id: string, change: TaskChange) => {
    const current = () => scope.current === value && value.taskChanges.get(id) === change;
    try {
      const task = await read<Task>(generation, taskPath(id));
      if (!current()) return;
      if (task.task_id !== id || task.project_id !== value.projectId || task.version < change.version) {
        void refresh(value.projectId, generation); return;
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
      if (!batch || batch.schema_revision !== "p1-sync-r1" || batch.stream_id !== value.streamId
          || !Number.isSafeInteger(batch.cursor) || batch.cursor < value.consumedCursor
          || !Array.isArray(batch.events) || batch.events.length > 32 || batch.events.some((e, i) =>
            e.project_id !== value.projectId || e.cursor !== value.consumedCursor + i + 1
            || !Number.isSafeInteger(e.aggregate_version) || e.aggregate_version < 0)
          || batch.cursor !== (batch.events.at(-1)?.cursor ?? value.consumedCursor)) {
        clearScope(); void refresh(value.projectId, generation); return;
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
        const queued = event.event_type === "task.agent_run_queued" && event.schema_version === "p2-task-agent-event-r1";
        const sessionDeleted = event.event_type === "task.agent_session_deleted"
          && event.schema_version === "p2-agent-session-event-r1";
        const task = value.taskChanges.get(id);
        if (event.aggregate_kind === "task" && task && (queued || sessionDeleted || event.schema_version === "p1-task-event-r1"
            || event.schema_version === "p2-work-item-accepted-event-r1"
            || event.schema_version === "p2-workspace-handoff-input-r1"
            || (event.schema_version === "p2-verification-r1" && event.event_type === "verification.accepted"))) {
          // A new Run changes the Task projection even when the Task revision is unchanged.
          if (queued || sessionDeleted || event.aggregate_version > task.version) {
            const change = { cursor: event.cursor, version: Math.max(task.version, event.aggregate_version) };
            value.taskChanges.set(id, change);
            changedTasks.set(id, change);
          }
        } else needsSnapshot = true;
        return true;
      }).reverse();
      if (deletedTasks.length) {
        setTaskViews(previous => {
          const next = new Map(previous);
          for (const taskId of deletedTasks) next.delete(taskId);
          return next;
        });
      }
      if (recent.length) setEvents(previous => [...recent, ...previous].slice(0, EVENT_LIMIT));
      if (needsSnapshot) void refresh(value.projectId, generation);
      else {
        for (const [id, change] of changedTasks) void refreshTask(value, generation, id, change);
        scheduleInboxRefresh(value.projectId, generation);
        if (snapshotReady.current) setConnection("live");
      }
    } else if (notice.kind === "access_revoked") {
      denied(new HubError("access_revoked", 403));
    } else if (notice.kind === "incompatible") {
      clearScope(); setConnection("incompatible");
    } else if (notice.kind === "reset") {
      clearScope(); void refresh(value.projectId, generation);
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

  // Keep confirmed replies durable until the current session has actually rendered them.
  useEffect(() => {
    const shown = displayedReceipt;
    if (!shown || !matches(shown.generation, shown.epoch)) return;
    const key = shown.receipt.idempotency_key;
    void invoke("hub_ack", { generation: shown.generation, key }).then(() => {
      if (matches(shown.generation, shown.epoch)) {
        setPending(previous => previous.filter(item => item.idempotency_key !== key));
      }
    }).catch(reason => {
      if (matches(shown.generation, shown.epoch)) setError(codeOf(reason) + " · 结果记录保留在本机");
    });
  }, [displayedReceipt]);

  useEffect(() => {
    const shown = displayedRejection;
    if (!shown || !matches(shown.generation, shown.epoch)) return;
    const key = shown.rejection.idempotency_key;
    void invoke("hub_ack", { generation: shown.generation, key }).then(() => {
      if (matches(shown.generation, shown.epoch)) {
        setPending(previous => previous.filter(item => item.idempotency_key !== key));
      }
    }).catch(reason => {
      if (matches(shown.generation, shown.epoch)) setError(codeOf(reason) + " · 拒绝记录保留在本机");
    });
  }, [displayedRejection]);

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
    active.current = null; running.current = false; setRenderedGeneration(null);
    project.current = ""; clearScope();
    setBusy(false); setIdentity(null); setProjects([]); setProjectsNextCursor(null); setLoadingMoreProjects(false); setPending([]); setStackHealth(null); setError(""); setConnection("connecting");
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
      setError(codeOf(reason)); if (!denied(reason)) setConnection("disconnected");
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
    active.current = null; running.current = false; setRenderedGeneration(null); project.current = "";
    clearScope();
    setBusy(false); setIdentity(null); setProjects([]); setProjectsNextCursor(null); setLoadingMoreProjects(false); setPending([]); setStackHealth(null); setConnection("disconnected");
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
    const requestScope = scope.current;
    const matchesQuery = () => matches(generation, expected)
      && scope.current === requestScope && (!isCurrent || isCurrent());
    if (!matchesQuery()) throw new HubError("session_changed");
    try {
      const value = await read<T>(generation, route);
      if (!matchesQuery()) throw new HubError("session_changed");
      return value;
    } catch (reason) {
      if (!matchesQuery()) throw new HubError("session_changed");
      // Scoped callers display their own errors; current authorization failures still revoke access here.
      if (!sessionChanged(reason) && (denied(reason) || !isCurrent)) setError(codeOf(reason));
      throw reason;
    }
  };
  const execute = async (command: HubRequest, retry = false, owner = renderedGeneration): Promise<CommandOutcome> => {
    const generation = owner;
    const expected = epoch.current;
    const key = command.idempotency_key;
    if (!generation || !matches(generation, expected) || !key || running.current) {
      return { ok: false, error: running.current ? "当前有命令正在执行" : "session_changed" };
    }
    running.current = true; setBusy(true); setDisplayedReceipt(null); setError("");
    setPending(previous => previous.some(item => item.idempotency_key === key)
      ? previous : [...previous, { ...command, generation }]);
    try {
      const result = retry ? await invoke<Reply>("hub_retry", { generation, key }) : await request(generation, command);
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
        setDisplayedRejection({ rejection, generation, epoch: expected });
        setReceiptHistory(previous => [
          {
            receipt: {
              command_id: "",
              idempotency_key: rejection.idempotency_key,
              status: rejection.status,
              result: rejection.result,
            },
            route: command.route,
            recordedAt: new Date(now()).toISOString(),
          },
          ...previous.filter(item => item.receipt.idempotency_key !== rejection.idempotency_key),
        ].slice(0, RECEIPT_HISTORY_LIMIT));
        setError(rejection.code);
        return { ok: false, error: rejection.code };
      }
      if (!result.receipt) {
        const code = String(result.body.code ?? "command_unconfirmed");
        if (!denied(new HubError(code, result.status))) setError(`${code} · 操作结果待确认`);
        return { ok: false, error: code };
      }
      setDisplayedReceipt({ receipt: result.receipt, generation, epoch: expected });
      setReceiptHistory(previous => [
        { receipt: result.receipt, route: command.route, recordedAt: new Date(now()).toISOString() },
        ...previous.filter(item => item.receipt.idempotency_key !== result.receipt.idempotency_key),
      ].slice(0, RECEIPT_HISTORY_LIMIT));
      void refresh(project.current, generation);
      const body = (result.receipt.result.task as Record<string, unknown> | undefined) ?? result.receipt.result;
      const rejected = result.receipt.status >= 400;
      return {
        ok: !rejected,
        receipt: result.receipt,
        error: rejected ? String(body?.code ?? `HTTP ${result.receipt.status}`) : undefined,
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
      if (matches(generation, expected)) { running.current = false; setBusy(false); }
    }
  };
  const command = (route: string, body: Record<string, unknown>, method: "POST" | "PATCH" = "POST"): Promise<CommandOutcome> => {
    if (!renderedGeneration || renderedGeneration !== active.current) return Promise.resolve({ ok: false, error: "session_changed" });
    if (connection !== "live") return Promise.resolve({ ok: false, error: "离线只读状态，重连后恢复写入" });
    if (busy || running.current) return Promise.resolve({ ok: false, error: "当前有命令正在执行" });
    if (pending.some(p => p.route === route && p.method === method)) {
      const msg = "该接口有上次未确认的操作，请先核对结果";
      setError(msg);
      return Promise.resolve({ ok: false, error: msg });
    }
    return execute({ method, route, body, idempotency_key: crypto.randomUUID() });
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
  const unsubscribeServiceLogs = () => {
    void invoke("hub_unsubscribe_service_logs").catch(() => {});
  };
  const whyCannot = (action?: string): string | undefined => {
    if (connection !== "live") return "需保持实时连接状态才能写入";
    if (busy) return "当前有操作正在提交，请等待响应";
    if (!snapshot) return "尚未加载项目快照";
    if (action && !snapshot.available_actions.includes(action)) {
      const label = ACTION_META[action]?.label ?? action;
      return `当前账号没有「${label}」权限`;
    }
    return undefined;
  };
  return { identity, projects, projectsNextCursor, loadingMoreProjects, loadMoreProjects, reloadProjects, snapshot, inbox, inboxError, tasks, connection, error, events, previewRevision,
    now, stackHealth, refreshStackHealth,
    receipt: displayedReceipt?.receipt ?? null, receiptHistory, pending, busy,
    connect, disconnect, selectProject, refresh, refreshInbox, query, postRead, command, submitSecret, openPreview, closePreviews, subscribeServiceLogs, unsubscribeServiceLogs, generation: renderedGeneration,
    clearError: () => setError(""),
    retry: (original: PendingCommand) => {
      if (!busy && connection === "live") void execute(original, true, original.generation);
    },
    writable: connection === "live" && !busy,
    can: (action: string) => connection === "live" && !busy && !!snapshot?.available_actions.includes(action),
    whyCannot,
  };
}

export type Hub = ReturnType<typeof useHub>;
