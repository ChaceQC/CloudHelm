import { invoke } from "@tauri-apps/api/core";
import { useEffect, useRef, useState } from "react";
import {
  changePassword as apiChangePassword,
  codeOf, HubError,
  loginWithPairing as apiLoginWithPairing,
  loginWithPassword as apiLoginWithPassword,
  logoutSession as apiLogoutSession,
  parseBridgeError, read,
} from "../api";
import { clearQueryCache } from "../lib/queryCache";
import type {
  Connected, Connection, Identity, PendingCommand, Project, StackHealthView,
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
  const [projectsNextCursor, setProjectsNextCursor] = useState<string | null>(null);
  const [loadingMoreProjects, setLoadingMoreProjects] = useState(false);
  const [selectedProjectId, setSelectedProjectId] = useState("");
  const [stackHealth, setStackHealth] = useState<StackHealthView | null>(null);

  const transitionsRef = useRef<Promise<void>>(Promise.resolve());

  const matches = (generation: string, expected: number) =>
    refs.activeGenRef.current === generation && refs.epochRef.current === expected;

  const transition = (forget: boolean) => {
    const next = transitionsRef.current.then(() => invoke<string>("hub_transition", { forget }));
    transitionsRef.current = next.then(() => {}, () => {});
    return next;
  };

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

  const resetForConnect = () => {
    const expected = ++refs.epochRef.current;
    const reqSeq = ++refs.projectsReqSeqRef.current;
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
    setProjects([]);
    setProjectsNextCursor(null);
    setLoadingMoreProjects(false);
    setPending([]);
    setStackHealth(null);
    setError("");
    setConnection("connecting");
    return { expected, reqSeq };
  };

  const revokeWholeSession = () => {
    ++refs.epochRef.current;
    ++refs.projectsReqSeqRef.current;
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
    setProjects([]);
    setProjectsNextCursor(null);
    setLoadingMoreProjects(false);
    setPending([]);
    setStackHealth(null);
    setConnection("revoked");
  };

  const connect = async (baseUrl: string, importCredential: boolean, devLoopback: boolean) => {
    const { expected, reqSeq } = resetForConnect();
    try {
      const generation = await transition(false);
      if (refs.epochRef.current !== expected) return;
      const connected = await invoke<Connected>("hub_connect", { generation, baseUrl, importCredential, devLoopback })
        .catch(reason => { throw parseBridgeError(reason, "authentication_failed"); });
      await finalizeConnected(connected, generation, expected, reqSeq);
    } catch (reason) {
      if (refs.epochRef.current !== expected) return;
      const parsed = reason instanceof HubError ? reason : parseBridgeError(reason, "authentication_failed");
      setError(parsed.serverMessage ?? parsed.code);
      if (!handleAuthError(parsed)) setConnection("disconnected");
    }
  };

  const loginPassword = async (
    baseUrl: string,
    username: string,
    password: string,
    devLoopback: boolean,
  ): Promise<{ ok: boolean; error?: HubError }> => {
    const { expected, reqSeq } = resetForConnect();
    try {
      const generation = await transition(false);
      if (refs.epochRef.current !== expected) return { ok: false, error: new HubError("session_changed") };
      const connected = await apiLoginWithPassword(generation, baseUrl, username, password, devLoopback);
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
  ): Promise<{ ok: boolean; error?: HubError }> => {
    const { expected, reqSeq } = resetForConnect();
    try {
      const generation = await transition(false);
      if (refs.epochRef.current !== expected) return { ok: false, error: new HubError("session_changed") };
      const connected = await apiLoginWithPairing(generation, baseUrl, pairingCode, devLoopback);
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

  const changePassword = async (currentPassword: string, newPassword: string) => {
    const generation = refs.renderedGenRef.current;
    if (!generation || generation !== refs.activeGenRef.current) throw new HubError("session_changed");
    return apiChangePassword(generation, currentPassword, newPassword);
  };

  const disconnect = async (forget = false) => {
    const expected = ++refs.epochRef.current;
    ++refs.projectsReqSeqRef.current;
    refs.activeGenRef.current = null;
    refs.renderedGenRef.current = null;
    clearInFlight();
    setRenderedGeneration(null);
    refs.projectRef.current = "";
    setSelectedProjectId("");
    clearProjectCache();
    setProjectAccessDenied(false);
    setProjectAccessError("");
    setIdentity(null);
    setProjects([]);
    setProjectsNextCursor(null);
    setLoadingMoreProjects(false);
    setPending([]);
    setStackHealth(null);
    setConnection("disconnected");
    clearQueryCache();
    try {
      const next = transitionsRef.current.then(() => apiLogoutSession(forget));
      transitionsRef.current = next.then(() => {}, () => {});
      await next;
    } catch (reason) {
      if (refs.epochRef.current === expected) setError(codeOf(reason));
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

  return {
    identity, projectsNextCursor, loadingMoreProjects, selectedProjectId, stackHealth,
    refreshStackHealth, selectProject, reloadProjects, loadMoreProjects,
    connect, loginPassword, loginPairing, changePassword, disconnect, openPreview,
    revokeWholeSession,
  };
}
