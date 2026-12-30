import { useCallback, useRef, useState } from "react";
import { ACTION_META } from "../lib/status";
import type {
  PendingCommand, Project, ProjectInbox, ProjectOverview, ProjectOverviewCounts,
} from "../types";
import {
  EMPTY_ACTIONS, EMPTY_DELETED_SET, EMPTY_ENVIRONMENTS,
  type HubSharedRefs, type SyncScope,
} from "./types";
import { useHubCommands } from "./useHubCommands";
import { useHubSession } from "./useHubSession";
import { useHubSync } from "./useHubSync";

export function useHub() {
  const [projects, setProjects] = useState<Project[]>([]);
  const [error, setError] = useState("");
  const [renderedGeneration, setRenderedGeneration] = useState<string | null>(null);

  const projectRef = useRef("");
  const revisionRef = useRef(0);
  const scopeEpochRef = useRef(0);
  const epochRef = useRef(0);
  const projectsReqSeqRef = useRef(0);
  const activeGenRef = useRef<string | null>(null);
  const renderedGenRef = useRef<string | null>(null);
  renderedGenRef.current = renderedGeneration;
  const inFlightRef = useRef(new Set<string>());
  const hubTimeOriginRef = useRef<number | null>(null);
  const overviewRef = useRef<ProjectOverview | null>(null);
  const inboxRef = useRef<ProjectInbox | null>(null);
  const pendingRef = useRef<PendingCommand[]>([]);
  const scopeRef = useRef<SyncScope | null>(null);
  const previewEpochRef = useRef(0);
  const lastOverviewCursorRef = useRef(0);
  const lastInboxCursorRef = useRef(0);

  const sharedRefs = useRef<HubSharedRefs>({
    projectRef,
    revisionRef,
    scopeEpochRef,
    epochRef,
    projectsReqSeqRef,
    activeGenRef,
    renderedGenRef,
    inFlightRef,
    hubTimeOriginRef,
    overviewRef,
    inboxRef,
    pendingRef,
    scopeRef,
    previewEpochRef,
    lastOverviewCursorRef,
    lastInboxCursorRef,
  }).current;

  const resetFeedbackRef = useRef<() => void>(() => {});
  const revokeSessionRef = useRef<() => void>(() => {});

  const now = useCallback(
    () => (sharedRefs.hubTimeOriginRef.current === null
      ? Date.now()
      : sharedRefs.hubTimeOriginRef.current + performance.now()),
    [sharedRefs],
  );

  const sync = useHubSync({
    refs: sharedRefs,
    setError,
    setProjects,
    onResetFeedback: () => resetFeedbackRef.current(),
    onRevokeSession: () => revokeSessionRef.current(),
  });

  const availableActions: readonly string[] = sync.overview?.available_actions ?? EMPTY_ACTIONS;

  const commands = useHubCommands({
    refs: sharedRefs,
    connection: sync.connection,
    domainRevs: sync.domainRevs,
    availableActions,
    now,
    setError,
    setDomainRevs: sync.setDomainRevs,
    recordDeleted: sync.recordDeleted,
    refresh: sync.refresh,
    refreshInbox: sync.refreshInbox,
    rebuildProjectAfterPermissionChange: sync.rebuildProjectAfterPermissionChange,
    handleAuthError: sync.handleAuthError,
    onRevokeSession: () => revokeSessionRef.current(),
  });
  resetFeedbackRef.current = commands.resetFeedback;

  const session = useHubSession({
    refs: sharedRefs,
    renderedGeneration,
    setRenderedGeneration,
    projects,
    setProjects,
    setError,
    setPending: commands.setPending,
    setConnection: sync.setConnection,
    setProjectAccessDenied: sync.setProjectAccessDenied,
    setProjectAccessError: sync.setProjectAccessError,
    clearInFlight: commands.clearInFlight,
    clearProjectCache: sync.clearProjectCache,
    loadPending: commands.loadPending,
    refresh: sync.refresh,
    handleAuthError: sync.handleAuthError,
  });
  revokeSessionRef.current = session.revokeWholeSession;

  const environments = sync.overview?.environments ?? EMPTY_ENVIRONMENTS;
  const counts: ProjectOverviewCounts | null = sync.overview?.counts ?? null;

  const deletedIdsOf = useCallback(
    (kind: string): ReadonlySet<string> => sync.deletedObjects[kind] ?? EMPTY_DELETED_SET,
    [sync.deletedObjects],
  );

  const whyCannot = (action?: string, lockKey?: string): string | undefined => {
    if (sync.projectAccessDenied) return sync.projectAccessError || "当前账号无权查看该项目";
    if (sync.connection !== "live") return "需保持实时连接状态才能写入";
    if (lockKey && commands.inFlightKeys.has(lockKey)) return "当前操作正在提交，请等待响应";
    if (!sync.overview) return "尚未加载项目概览";
    if (action && !availableActions.includes(action)) {
      const label = ACTION_META[action]?.label ?? action;
      return `当前账号没有「${label}」权限`;
    }
    return undefined;
  };

  return {
    identity: session.identity,
    savedAccounts: session.savedAccounts,
    currentHubUrl: session.currentHubUrl,
    currentAccountId: session.currentAccountId,
    autoLoggingInAccount: session.autoLoggingInAccount,
    projects,
    projectsNextCursor: session.projectsNextCursor,
    loadingMoreProjects: session.loadingMoreProjects,
    loadMoreProjects: session.loadMoreProjects,
    reloadProjects: session.reloadProjects,
    selectedProjectId: session.selectedProjectId,
    overview: sync.overview,
    project: sync.overview?.project ?? null,
    environments,
    counts,
    availableActions,
    inbox: sync.inbox,
    inboxError: sync.inboxError,
    connection: sync.connection,
    projectAccessDenied: sync.projectAccessDenied,
    projectAccessError: sync.projectAccessError,
    error,
    events: sync.events,
    previewRevision: sync.previewRevision,
    domainRevs: sync.domainRevs,
    deletedObjects: sync.deletedObjects,
    deletedObjectVersions: sync.deletedObjectVersions,
    deletedIdsOf,
    scopeEpoch: sync.scopeEpoch,
    now,
    stackHealth: session.stackHealth,
    refreshStackHealth: session.refreshStackHealth,
    receipt: commands.lastFeedback?.receipt ?? null,
    lastFeedback: commands.lastFeedback,
    receiptHistory: commands.receiptHistory,
    refreshReceiptOperations: commands.refreshReceiptOperations,
    pending: commands.pending,
    inFlightKeys: commands.inFlightKeys,
    isBusy: commands.isBusy,
    refreshSavedAccounts: session.refreshSavedAccounts,
    loginPassword: session.loginPassword,
    loginPairing: session.loginPairing,
    loginSavedAccount: session.loginSavedAccount,
    removeSavedAccount: session.removeSavedAccount,
    setAccountAutoLogin: session.setAccountAutoLogin,
    cancelAutoLogin: session.cancelAutoLogin,
    switchToLoginPicker: session.switchToLoginPicker,
    changePassword: session.changePassword,
    disconnect: session.disconnect,
    selectProject: session.selectProject,
    refresh: sync.refresh,
    refreshInbox: sync.refreshInbox,
    query: commands.query,
    postRead: commands.postRead,
    command: commands.command,
    submitSecret: commands.submitSecret,
    openPreview: session.openPreview,
    closePreviews: sync.closePreviews,
    subscribeServiceLogs: commands.subscribeServiceLogs,
    unsubscribeServiceLogs: commands.unsubscribeServiceLogs,
    unsubscribeStream: sync.unsubscribeStream,
    generation: renderedGeneration,
    clearError: () => setError(""),
    retry: commands.retry,
    writable: sync.connection === "live" && !sync.projectAccessDenied,
    connectedLive: sync.connection === "live",
    can: (action: string, lockKey?: string) =>
      sync.connection === "live"
      && !sync.projectAccessDenied
      && (!lockKey || !commands.inFlightKeys.has(lockKey))
      && availableActions.includes(action),
    whyCannot,
  };
}

export type Hub = ReturnType<typeof useHub>;
