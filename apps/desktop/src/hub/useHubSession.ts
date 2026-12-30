import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  changePassword as apiChangePassword,
  codeOf,
  HubError,
  listSavedAccounts as apiListSavedAccounts,
  loginSavedAccount as apiLoginSavedAccount,
  loginWithPairing as apiLoginWithPairing,
  loginWithPassword as apiLoginWithPassword,
  logoutSession as apiLogoutSession,
  parseBridgeError,
  read,
  removeSavedAccount as apiRemoveSavedAccount,
  setAccountAutoLogin as apiSetAccountAutoLogin,
} from "../api";
import { isSavedSessionExpiredError } from "../lib/accountVisuals";
import { clearQueryCache } from "../lib/queryCache";
import type {
  Connected,
  Connection,
  HubSessionRefreshedPayload,
  HubSessionRevokedPayload,
  Identity,
  PendingCommand,
  Project,
  SavedAccount,
  StackHealthView,
} from "../types";
import type { HubSharedRefs, RefreshOptions } from "./types";

interface UseHubSessionParams {
  refs: HubSharedRefs;
  renderedGeneration: string | null;
  setRenderedGeneration: (value: string | null) => void;
  projects: Project[];
  setProjects: React.Dispatch<React.SetStateAction<Project[]>>;
  setError: (value: string) => void;
  setPending: React.Dispatch<React.SetStateAction<PendingCommand[]>>;
  setConnection: React.Dispatch<React.SetStateAction<Connection>>;
  setProjectAccessDenied: (value: boolean) => void;
  setProjectAccessError: (value: string) => void;
  clearInFlight: () => void;
  clearProjectCache: (options?: { keepFeedback?: boolean }) => void;
  loadPending: (generation: string, expected: number) => Promise<PendingCommand[]>;
  refresh: (id?: string, generation?: string | null, options?: RefreshOptions) => Promise<void>;
  handleAuthError: (reason: unknown, route?: string) => boolean;
}

export interface LoginOptions {
  rememberAccount?: boolean;
  autoLogin?: boolean;
}

export interface RemoveAccountOptions {
  revokeRemote?: boolean;
  purgeCache?: boolean;
}

function safeListen<T>(
  eventName: string,
  handler: (payload: T) => void,
): () => void {
  let cancelled = false;
  let unlisten: (() => void) | undefined;
  try {
    const maybePromise = listen<T>(eventName, event => {
      if (event && event.payload !== undefined) handler(event.payload);
    });
    if (maybePromise && typeof maybePromise.then === "function") {
      void maybePromise
        .then(stop => {
          if (typeof stop !== "function") return;
          if (cancelled) stop();
          else unlisten = stop;
        })
        .catch(() => {});
    }
  } catch {
    // 非 Tauri 或测试环境下安全降级
  }
  return () => {
    cancelled = true;
    unlisten?.();
  };
}

export function useHubSession({
  refs,
  renderedGeneration,
  setRenderedGeneration,
  setProjects,
  setError,
  setPending,
  setConnection,
  setProjectAccessDenied,
  setProjectAccessError,
  clearInFlight,
  clearProjectCache,
  loadPending,
  refresh,
  handleAuthError,
}: UseHubSessionParams) {
  const [identity, setIdentity] = useState<Identity | null>(null);
  const [savedAccounts, setSavedAccounts] = useState<SavedAccount[]>([]);
  const [currentHubUrl, setCurrentHubUrl] = useState("");
  const [currentAccountId, setCurrentAccountId] = useState<string | null>(null);
  const [autoLoggingInAccount, setAutoLoggingInAccount] = useState<SavedAccount | null>(null);
  const [projectsNextCursor, setProjectsNextCursor] = useState<string | null>(null);
  const [loadingMoreProjects, setLoadingMoreProjects] = useState(false);
  const [selectedProjectId, setSelectedProjectId] = useState("");
  const [stackHealth, setStackHealth] = useState<StackHealthView | null>(null);

  const transitionsRef = useRef<Promise<void>>(Promise.resolve());
  const identityRef = useRef<Identity | null>(null);
  identityRef.current = identity;
  const savedAccountsRef = useRef<SavedAccount[]>([]);
  savedAccountsRef.current = savedAccounts;
  const autoLoginAttemptedRef = useRef(false);

  const matches = (generation: string, expected: number) =>
    refs.activeGenRef.current === generation && refs.epochRef.current === expected;

  const transition = (forget: boolean) => {
    const next = transitionsRef.current.then(() => invoke<string>("hub_transition", { forget }));
    transitionsRef.current = next.then(() => {}, () => {});
    return next;
  };

  const refreshSavedAccounts = useCallback(async (): Promise<SavedAccount[]> => {
    try {
      const list = await apiListSavedAccounts();
      const next = Array.isArray(list) ? list : [];
      savedAccountsRef.current = next;
      setSavedAccounts(next);
      return next;
    } catch {
      return savedAccountsRef.current;
    }
  }, []);

  const refreshStackHealth = async (generation = refs.renderedGenRef.current) => {
    const expected = refs.epochRef.current;
    if (!generation || !matches(generation, expected)) return null;
    try {
      const value = await read<StackHealthView>(generation, "/api/health/stack");
      if (!matches(generation, expected)) return null;
      setStackHealth(value);
      return value;
    } catch (reason) {
      if (matches(generation, expected)) handleAuthError(reason);
      return null;
    }
  };

  useEffect(() => {
    if (!renderedGeneration || !identity) return;
    const id = setInterval(() => { void refreshStackHealth(renderedGeneration); }, 30_000);
    return () => clearInterval(id);
  }, [renderedGeneration, identity]);

  const selectProject = (id: string, generation = refs.renderedGenRef.current) => {
    if (!id || !generation || generation !== refs.activeGenRef.current) return;
    if (id !== refs.projectRef.current) {
      if (refs.projectRef.current) clearProjectCache();
      refs.projectRef.current = id;
      setSelectedProjectId(id);
    }
    setProjectAccessDenied(false);
    setProjectAccessError("");
    void refresh(id, generation);
  };

  const reloadProjects = async (selectId?: string, generation = refs.renderedGenRef.current) => {
    const expected = refs.epochRef.current;
    if (!generation || !matches(generation, expected)) return;
    const reqSeq = ++refs.projectsReqSeqRef.current;
    const page = await read<{ items: Project[]; next_cursor: string | null }>(generation, "/api/projects?limit=50");
    if (!matches(generation, expected) || refs.projectsReqSeqRef.current !== reqSeq) return;
    setProjects(page.items);
    setProjectsNextCursor(page.next_cursor);
    if (selectId) selectProject(selectId, generation);
    else if (!refs.projectRef.current && page.items[0]) selectProject(page.items[0].project_id, generation);
  };

  const loadMoreProjects = async () => {
    const generation = refs.renderedGenRef.current;
    const expected = refs.epochRef.current;
    const cursor = projectsNextCursor;
    if (!generation || !cursor || loadingMoreProjects || !matches(generation, expected)) return;
    const reqSeq = ++refs.projectsReqSeqRef.current;
    setLoadingMoreProjects(true);
    try {
      const page = await read<{ items: Project[]; next_cursor: string | null }>(
        generation,
        `/api/projects?after=${encodeURIComponent(cursor)}&limit=50`,
      );
      if (!matches(generation, expected) || refs.projectsReqSeqRef.current !== reqSeq) return;
      setProjects(previous => {
        const seen = new Set(previous.map(item => item.project_id));
        return [...previous, ...page.items.filter(item => !seen.has(item.project_id))];
      });
      setProjectsNextCursor(page.next_cursor);
    } catch (reason) {
      if (matches(generation, expected) && refs.projectsReqSeqRef.current === reqSeq && !handleAuthError(reason)) {
        setError(codeOf(reason));
      }
    } finally {
      if (matches(generation, expected) && refs.projectsReqSeqRef.current === reqSeq) {
        setLoadingMoreProjects(false);
      }
    }
  };

  const clearLocalState = (
    nextConnection: Connection,
    options?: { clearError?: boolean; clearAutoLogin?: boolean },
  ) => {
    refs.activeGenRef.current = null;
    refs.renderedGenRef.current = null;
    clearQueryCache();
    clearInFlight();
    setRenderedGeneration(null);
    refs.projectRef.current = "";
    setSelectedProjectId("");
    clearProjectCache();
    setProjectAccessDenied(false);
    setProjectAccessError("");
    setIdentity(null);
    setCurrentHubUrl("");
    setCurrentAccountId(null);
    if (options?.clearAutoLogin) setAutoLoggingInAccount(null);
    setProjects([]);
    setProjectsNextCursor(null);
    setLoadingMoreProjects(false);
    setPending([]);
    setStackHealth(null);
    if (options?.clearError) setError("");
    setConnection(nextConnection);
  };

  const resetForConnect = (options?: { keepAutoLogin?: boolean }) => {
    const expected = ++refs.epochRef.current;
    const reqSeq = ++refs.projectsReqSeqRef.current;
    clearLocalState("connecting", {
      clearError: true,
      clearAutoLogin: !options?.keepAutoLogin,
    });
    return { expected, reqSeq };
  };

  const revokeWholeSession = () => {
    ++refs.epochRef.current;
    ++refs.projectsReqSeqRef.current;
    clearLocalState("revoked", { clearError: false, clearAutoLogin: true });
  };

  const finalizeConnected = async (
    connected: Connected,
    generation: string,
    expected: number,
    reqSeq: number,
  ) => {
    if (refs.epochRef.current !== expected || connected.generation !== generation) return;
    refs.activeGenRef.current = generation;
    refs.renderedGenRef.current = generation;
    setRenderedGeneration(generation);
    setIdentity(connected.identity);
    setCurrentHubUrl(connected.base_url);
    setCurrentAccountId(connected.account_id || null);
    setAutoLoggingInAccount(null);
    void refreshSavedAccounts();
    await loadPending(generation, expected);
    void refreshStackHealth(generation);
    const page = await read<{ items: Project[]; next_cursor: string | null }>(
      generation,
      "/api/projects?limit=50",
      { force: true },
    );
    if (!matches(generation, expected) || refs.projectsReqSeqRef.current !== reqSeq) return;
    setProjects(page.items);
    setProjectsNextCursor(page.next_cursor);
    if (page.items[0]) selectProject(page.items[0].project_id, generation);
    else setConnection("live");
  };

  const loginPassword = async (
    baseUrl: string,
    username: string,
    password: string,
    devLoopback: boolean,
    options?: LoginOptions,
  ): Promise<{ ok: boolean; error?: HubError }> => {
    const rememberAccount = options?.rememberAccount ?? true;
    const autoLogin = rememberAccount ? (options?.autoLogin ?? false) : false;
    const { expected, reqSeq } = resetForConnect();
    try {
      const generation = await transition(false);
      if (refs.epochRef.current !== expected) return { ok: false, error: new HubError("session_changed") };
      const connected = await apiLoginWithPassword(
        generation,
        baseUrl,
        username,
        password,
        devLoopback,
        rememberAccount,
        autoLogin,
      );
      await finalizeConnected(connected, generation, expected, reqSeq);
      return { ok: true };
    } catch (reason) {
      if (refs.epochRef.current !== expected) return { ok: false, error: new HubError("session_changed") };
      const parsed = reason instanceof HubError ? reason : parseBridgeError(reason, "authentication_failed");
      setError(parsed.serverMessage ?? parsed.code);
      if (!handleAuthError(parsed)) setConnection("disconnected");
      return { ok: false, error: parsed };
    }
  };

  const loginPairing = async (
    baseUrl: string,
    pairingCode: string,
    devLoopback: boolean,
    options?: LoginOptions,
  ): Promise<{ ok: boolean; error?: HubError }> => {
    const rememberAccount = options?.rememberAccount ?? true;
    const autoLogin = rememberAccount ? (options?.autoLogin ?? false) : false;
    const { expected, reqSeq } = resetForConnect();
    try {
      const generation = await transition(false);
      if (refs.epochRef.current !== expected) return { ok: false, error: new HubError("session_changed") };
      const connected = await apiLoginWithPairing(
        generation,
        baseUrl,
        pairingCode,
        devLoopback,
        rememberAccount,
        autoLogin,
      );
      await finalizeConnected(connected, generation, expected, reqSeq);
      return { ok: true };
    } catch (reason) {
      if (refs.epochRef.current !== expected) return { ok: false, error: new HubError("session_changed") };
      const parsed = reason instanceof HubError ? reason : parseBridgeError(reason, "authentication_failed");
      setError(parsed.serverMessage ?? parsed.code);
      if (!handleAuthError(parsed)) setConnection("disconnected");
      return { ok: false, error: parsed };
    }
  };

  const loginSavedAccount = async (
    accountId: string,
  ): Promise<{ ok: boolean; error?: HubError }> => {
    const { expected, reqSeq } = resetForConnect({ keepAutoLogin: true });
    try {
      const generation = await transition(false);
      if (refs.epochRef.current !== expected) return { ok: false, error: new HubError("session_changed") };
      const connected = await apiLoginSavedAccount(generation, accountId);
      await finalizeConnected(connected, generation, expected, reqSeq);
      return { ok: true };
    } catch (reason) {
      if (refs.epochRef.current !== expected) return { ok: false, error: new HubError("session_changed") };
      setAutoLoggingInAccount(null);
      const parsed = reason instanceof HubError ? reason : parseBridgeError(reason, "authentication_failed");
      setError(parsed.serverMessage ?? parsed.code);
      if (!handleAuthError(parsed)) setConnection("disconnected");
      if (isSavedSessionExpiredError(parsed) || parsed.code === "saved_account_not_found") {
        void refreshSavedAccounts();
      }
      return { ok: false, error: parsed };
    }
  };

  const removeSavedAccount = async (
    accountId: string,
    options?: RemoveAccountOptions,
  ): Promise<void> => {
    const revokeRemote = options?.revokeRemote ?? true;
    const purgeCache = options?.purgeCache ?? true;
    await apiRemoveSavedAccount(accountId, revokeRemote, purgeCache);
    await refreshSavedAccounts();
  };

  const setAccountAutoLogin = async (accountId: string, enabled: boolean): Promise<void> => {
    const updated = await apiSetAccountAutoLogin(accountId, enabled);
    if (Array.isArray(updated)) {
      savedAccountsRef.current = updated;
      setSavedAccounts(updated);
    } else {
      await refreshSavedAccounts();
    }
  };

  const cancelAutoLogin = async (): Promise<void> => {
    const expected = ++refs.epochRef.current;
    ++refs.projectsReqSeqRef.current;
    clearLocalState("disconnected", { clearError: true, clearAutoLogin: true });
    try {
      await transition(false);
    } catch (reason) {
      if (refs.epochRef.current === expected) setError(codeOf(reason));
    }
  };

  const switchToLoginPicker = async (): Promise<void> => {
    const expected = ++refs.epochRef.current;
    ++refs.projectsReqSeqRef.current;
    clearLocalState("disconnected", { clearError: true, clearAutoLogin: true });
    try {
      await transition(false);
    } catch (reason) {
      if (refs.epochRef.current === expected) setError(codeOf(reason));
    } finally {
      if (refs.epochRef.current === expected) {
        await refreshSavedAccounts();
      }
    }
  };

  const changePassword = async (currentPassword: string, newPassword: string) => {
    const generation = refs.renderedGenRef.current;
    if (!generation || generation !== refs.activeGenRef.current) throw new HubError("session_changed");
    return apiChangePassword(generation, currentPassword, newPassword);
  };

  const disconnect = async (removeAccount = false): Promise<void> => {
    const expected = ++refs.epochRef.current;
    ++refs.projectsReqSeqRef.current;
    clearLocalState("disconnected", { clearError: true, clearAutoLogin: true });
    try {
      const next = transitionsRef.current.then(() => apiLogoutSession(removeAccount));
      transitionsRef.current = next.then(() => {}, () => {});
      await next;
    } catch (reason) {
      if (refs.epochRef.current === expected) setError(codeOf(reason));
    } finally {
      if (refs.epochRef.current === expected) {
        await refreshSavedAccounts();
      }
    }
  };

  const openPreview = async (environmentId: string, expected: number) => {
    const generation = refs.renderedGenRef.current;
    if (!generation || generation !== refs.activeGenRef.current || !refs.scopeRef.current || refs.previewEpochRef.current !== expected) {
      throw new HubError("session_changed");
    }
    const label = await invoke<string>("preview_open", { generation, environmentId }).catch(reason => {
      throw refs.previewEpochRef.current === expected ? reason : new HubError("session_changed");
    });
    if (refs.previewEpochRef.current !== expected) {
      await invoke("preview_close", { label }).catch(() => {});
      throw new HubError("session_changed");
    }
  };

  const revokeWholeSessionRef = useRef(revokeWholeSession);
  revokeWholeSessionRef.current = revokeWholeSession;
  const loginSavedAccountRef = useRef(loginSavedAccount);
  loginSavedAccountRef.current = loginSavedAccount;

  useEffect(() => {
    const stopRefreshed = safeListen<HubSessionRefreshedPayload>(
      "hub-session-refreshed",
      payload => {
        if (!payload?.generation || payload.generation !== refs.activeGenRef.current) return;
        if (payload.identity) setIdentity(payload.identity);
      },
    );
    const stopRevoked = safeListen<HubSessionRevokedPayload>(
      "hub-session-revoked",
      payload => {
        if (!payload?.generation || payload.generation !== refs.activeGenRef.current) return;
        revokeWholeSessionRef.current();
        setError(payload.code || "refresh_token_revoked");
        void refreshSavedAccounts();
      },
    );
    return () => {
      stopRefreshed();
      stopRevoked();
    };
  }, [refs, refreshSavedAccounts, setError]);

  useEffect(() => {
    let active = true;
    void refreshSavedAccounts().then(accounts => {
      if (!active || autoLoginAttemptedRef.current) return;
      autoLoginAttemptedRef.current = true;
      if (refs.activeGenRef.current || identityRef.current) return;
      const target = accounts.find(account => account.auto_login && account.has_saved_session);
      if (!target) return;
      setAutoLoggingInAccount(target);
      void loginSavedAccountRef.current(target.account_id).finally(() => {
        if (active) setAutoLoggingInAccount(null);
      });
    });
    return () => {
      active = false;
    };
  }, [refs, refreshSavedAccounts]);

  return {
    identity,
    savedAccounts,
    currentHubUrl,
    currentAccountId,
    autoLoggingInAccount,
    projectsNextCursor,
    loadingMoreProjects,
    selectedProjectId,
    stackHealth,
    refreshSavedAccounts,
    refreshStackHealth,
    selectProject,
    reloadProjects,
    loadMoreProjects,
    loginPassword,
    loginPairing,
    loginSavedAccount,
    removeSavedAccount,
    setAccountAutoLogin,
    cancelAutoLogin,
    switchToLoginPicker,
    changePassword,
    disconnect,
    openPreview,
    revokeWholeSession,
  };
}
