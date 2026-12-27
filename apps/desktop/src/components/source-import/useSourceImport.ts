import { useEffect, useRef, useState } from "react";
import { useCommandAction } from "../../lib/useCommandAction";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  GitCredentialListView,
  GitPushConfigView,
  RepositoryListView,
  RepositoryView,
  SourceImportView,
  SourcePushListView,
  SourceRevisionListView,
  SourceRevisionView,
} from "../../types";
import type { Hub } from "../../useHub";

import {
  cleanPrefix,
  originLabel,
  repoName,
  shortBranch,
  type SourcePanelMode,
} from "./sourceHelpers";

export { cleanPrefix, originLabel, repoName, shortBranch, type SourcePanelMode };

export function useSourceImport({
  hub,
  projectId,
  projectRevision,
  sourceId,
  onChangeSourceId,
}: {
  hub: Hub;
  projectId: string;
  projectRevision: number;
  sourceId: string;
  onChangeSourceId: (value: string, selected?: SourceRevisionView) => void;
}) {
  const [manualInput, setManualInput] = useState(false);
  const [selectedRepoId, setSelectedRepoId] = useState("");
  const [panelMode, setPanelMode] = useState<SourcePanelMode>("closed");
  const [sourceKind, setSourceKind] = useState<"git_url" | "empty_repo">("git_url");
  const [repoUrl, setRepoUrl] = useState("");
  const [gitRef, setGitRef] = useState("main");
  const [targetBranch, setTargetBranch] = useState("");
  const [remoteBranch, setRemoteBranch] = useState("main");
  const [forceWithLease, setForceWithLease] = useState(false);
  const [autoPushOnMerge, setAutoPushOnMerge] = useState(false);
  const [sourcePrefix, setSourcePrefix] = useState("");
  const [credentialId, setCredentialId] = useState("");
  const [pushNotice, setPushNotice] = useState("");
  const [trackedOp, setTrackedOp] = useState<{ repositoryId: string; operationId: string } | null>(null);
  const [trackedStatus, setTrackedStatus] = useState<SourceImportView | null>(null);

  const commandAction = useCommandAction(hub);
  const autoPushDirtyRef = useRef(false);
  const lastEmittedKeyRef = useRef("");
  const onChangeSourceIdRef = useRef(onChangeSourceId);
  onChangeSourceIdRef.current = onChangeSourceId;

  const projectBase = projectId ? `/api/projects/${encodeURIComponent(projectId)}` : "";
  const projectRev = hub.domainRevs.project;
  const mergeQueueRev = hub.domainRevs.mergeQueue;

  const reposQuery = useScopedQuery<RepositoryListView>({
    hub,
    route: projectBase ? `${projectBase}/repositories` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0repositories`,
    deps: [projectRev],
  });
  const repos = reposQuery.data?.items;
  const activeRepo = repos?.find(item => item.repository_id === selectedRepoId) ?? repos?.[0];
  const activeRepoId = activeRepo?.repository_id ?? "";
  const repoBase = projectBase && activeRepoId
    ? `${projectBase}/repositories/${encodeURIComponent(activeRepoId)}`
    : "";

  const revisionsQuery = useScopedQuery<SourceRevisionListView>({
    hub,
    route: projectBase && activeRepoId
      ? `${projectBase}/source-revisions?repository_id=${encodeURIComponent(activeRepoId)}`
      : undefined,
    enabled: Boolean(projectBase && activeRepoId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${activeRepoId}\0source-revisions`,
    deps: [projectRev, mergeQueueRev],
  });
  const credentialsQuery = useScopedQuery<GitCredentialListView>({
    hub,
    route: projectBase ? `${projectBase}/git-credentials` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0git-credentials`,
    deps: [projectRev],
  });
  const pushesQuery = useScopedQuery<SourcePushListView>({
    hub,
    route: repoBase ? `${repoBase}/pushes` : undefined,
    enabled: Boolean(repoBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${activeRepoId}\0pushes`,
    deps: [projectRev, mergeQueueRev],
  });
  const pushConfigQuery = useScopedQuery<GitPushConfigView>({
    hub,
    route: repoBase ? `${repoBase}/push-config` : undefined,
    enabled: Boolean(repoBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${activeRepoId}\0push-config`,
    deps: [projectRev, mergeQueueRev],
  });

  const revisions = revisionsQuery.data?.items ?? [];
  const credentials = credentialsQuery.data?.items ?? [];
  const pushes = pushesQuery.data?.items ?? [];
  const pushConfig = pushConfigQuery.data ?? null;
  const loading = reposQuery.loading || reposQuery.refreshing || revisionsQuery.loading || revisionsQuery.refreshing;

  useEffect(() => {
    autoPushDirtyRef.current = false;
    lastEmittedKeyRef.current = "";
    setSelectedRepoId("");
    setTrackedOp(null);
    setTrackedStatus(null);
  }, [projectId]);

  useEffect(() => {
    if (!activeRepoId) return;
    setSelectedRepoId(prev => (prev && repos?.some(r => r.repository_id === prev) ? prev : activeRepoId));
  }, [activeRepoId, repos]);

  useEffect(() => {
    if (!pushConfig) return;
    if (!autoPushDirtyRef.current && panelMode !== "push") {
      setAutoPushOnMerge(Boolean(pushConfig.auto_push_on_merge));
    }
  }, [pushConfig, panelMode]);

  const reloadAll = () => {
    reposQuery.reload();
    revisionsQuery.reload();
    credentialsQuery.reload();
    pushesQuery.reload();
    pushConfigQuery.reload();
  };

  useEffect(() => {
    if (!trackedOp || !projectBase) return;
    let active = true;
    const poll = () => {
      void hub.query<SourceImportView>(
        `${projectBase}/repositories/${encodeURIComponent(trackedOp.repositoryId)}/operations/${encodeURIComponent(trackedOp.operationId)}`,
        () => active,
      ).then(view => {
        if (!active) return;
        setTrackedStatus(view);
        if (view.state !== "accepted") {
          setTrackedOp(null);
          reposQuery.reload();
          revisionsQuery.reload();
        }
      }).catch(() => {});
    };
    poll();
    const id = setInterval(poll, 2500);
    return () => { active = false; clearInterval(id); };
  }, [trackedOp, projectBase, hub.generation]);

  const hasPendingPush = pushes.some(item => item.state === "accepted");
  const reloadPushesFn = pushesQuery.reload;
  useEffect(() => {
    if (!hasPendingPush) return;
    const id = setInterval(() => reloadPushesFn(), 2500);
    return () => clearInterval(id);
  }, [hasPendingPush, projectId, activeRepoId, hub.generation, reloadPushesFn]);

  const lookup = (id: string) => revisions.find(item => item.source_revision_id === id.trim());
  const selected = lookup(sourceId);

  useEffect(() => {
    if (!revisionsQuery.data) return;
    if (manualInput && !sourceId.trim()) return;
    const defaultRevId = activeRepo?.latest_source_revision_id || revisions[0]?.source_revision_id || "";
    const targetId = (sourceId && revisions.some(r => r.source_revision_id === sourceId.trim()))
      ? sourceId.trim()
      : defaultRevId;
    const item = targetId ? revisions.find(entry => entry.source_revision_id === targetId) : undefined;
    const sig = `${targetId}\0${item?.commit_sha ?? ""}\0${item?.repository_id ?? ""}`;
    if (sig === lastEmittedKeyRef.current) return;
    lastEmittedKeyRef.current = sig;
    onChangeSourceIdRef.current(targetId, item);
  }, [revisionsQuery.data, activeRepo?.latest_source_revision_id, sourceId, manualInput]);

  const handleUserChangeSource = (nextId: string) => {
    const item = lookup(nextId);
    lastEmittedKeyRef.current = `${nextId}\0${item?.commit_sha ?? ""}\0${item?.repository_id ?? ""}`;
    onChangeSourceId(nextId, item);
  };

  const openImportPanel = () => {
    commandAction.clearError();
    setPanelMode(panelMode === "import" ? "closed" : "import");
  };

  const openFetchPanel = () => {
    commandAction.clearError();
    setPushNotice("");
    setGitRef(shortBranch(activeRepo?.target_branch));
    setTargetBranch("");
    setRepoUrl("");
    setCredentialId(activeRepo?.credential_id || "");
    setPanelMode(panelMode === "fetch" ? "closed" : "fetch");
  };

  const openPushPanel = () => {
    commandAction.clearError();
    setPushNotice("");
    const defaultBranch = shortBranch(activeRepo?.target_branch);
    setTargetBranch("");
    setRemoteBranch(pushConfig?.remote_branch || defaultBranch);
    setRepoUrl("");
    setForceWithLease(false);
    autoPushDirtyRef.current = false;
    setAutoPushOnMerge(Boolean(pushConfig?.auto_push_on_merge));
    setCredentialId(pushConfig?.credential_id || activeRepo?.credential_id || "");
    setPanelMode(panelMode === "push" ? "closed" : "push");
  };

  const importLockKey = `project:${projectId}:repository-import`;
  const fetchLockKey = `project:${projectId}:repository-fetch`;
  const pushLockKey = `project:${projectId}:repository-push`;
  const pushConfigLockKey = `project:${projectId}:repository-push-config`;
  const importing = commandAction.isRunning(importLockKey) || hub.isBusy(importLockKey);
  const fetching = commandAction.isRunning(fetchLockKey) || hub.isBusy(fetchLockKey);
  const pushing = commandAction.isRunning(pushLockKey) || hub.isBusy(pushLockKey);
  const savingPushConfig = commandAction.isRunning(pushConfigLockKey) || hub.isBusy(pushConfigLockKey);
  const effectiveProjectRev = Math.max(projectRevision, pushConfig?.project_revision ?? 0);

  const handleImport = async () => {
    if (importing) return;
    const body: Record<string, unknown> = {
      expected_project_revision: projectRevision,
      source_kind: sourceKind,
      target_branch: targetBranch.trim() || "refs/heads/main",
      source_prefix: cleanPrefix(sourcePrefix),
      ...(sourceKind === "git_url" ? { repository_url: repoUrl.trim(), git_ref: gitRef.trim() || "main", ...(credentialId ? { credential_id: credentialId } : {}) } : {}),
    };
    const outcome = await commandAction.run(`${projectBase}/repositories`, body, "POST", { lockKey: importLockKey, actionKey: importLockKey });
    if (outcome.ok) {
      setPanelMode("closed");
      setRepoUrl("");
      const res = outcome.receipt?.result;
      const opId = typeof res?.operation_id === "string" ? res.operation_id : "";
      const repId = typeof res?.repository_id === "string" ? res.repository_id : "";
      if (opId && repId) { setTrackedOp({ repositoryId: repId, operationId: opId }); setTrackedStatus(null); }
      reposQuery.reload();
    }
  };

  const handleFetch = async () => {
    if (fetching || !repoBase || !activeRepoId) return;
    const body: Record<string, unknown> = {
      expected_project_revision: projectRevision,
      git_ref: gitRef.trim() || "main",
      ...(targetBranch.trim() ? { target_branch: targetBranch.trim() } : {}),
      ...(repoUrl.trim() ? { repository_url: repoUrl.trim() } : {}),
      ...(credentialId ? { credential_id: credentialId } : {}),
    };
    const outcome = await commandAction.run(`${repoBase}/fetches`, body, "POST", { lockKey: fetchLockKey, actionKey: fetchLockKey });
    if (outcome.ok) {
      setPanelMode("closed");
      const res = outcome.receipt?.result;
      const opId = typeof res?.operation_id === "string" ? res.operation_id : "";
      if (opId) { setTrackedOp({ repositoryId: activeRepoId, operationId: opId }); setTrackedStatus(null); }
      reposQuery.reload();
      revisionsQuery.reload();
    }
  };

  const handlePush = async () => {
    if (pushing || !repoBase) return;
    setPushNotice("");
    const body: Record<string, unknown> = {
      expected_project_revision: effectiveProjectRev,
      force_with_lease: forceWithLease,
      ...(targetBranch.trim() ? { source_branch: targetBranch.trim() } : {}),
      ...(remoteBranch.trim() ? { remote_branch: remoteBranch.trim() } : {}),
      ...(repoUrl.trim() ? { repository_url: repoUrl.trim() } : {}),
      ...(credentialId ? { credential_id: credentialId } : {}),
    };
    const outcome = await commandAction.run(`${repoBase}/pushes`, body, "POST", { lockKey: pushLockKey, actionKey: pushLockKey });
    if (outcome.ok) {
      setPushNotice("已提交推送任务，正在后台推送到远端仓库…");
      pushesQuery.reload();
      pushConfigQuery.reload();
      void hub.refresh();
    }
  };

  const handleSavePushConfig = async () => {
    if (savingPushConfig || !repoBase) return;
    setPushNotice("");
    const body: Record<string, unknown> = {
      expected_project_revision: effectiveProjectRev,
      auto_push_on_merge: autoPushOnMerge,
      ...(remoteBranch.trim() ? { remote_branch: remoteBranch.trim() } : {}),
      ...(repoUrl.trim() ? { repository_url: repoUrl.trim() } : {}),
      ...(credentialId ? { credential_id: credentialId } : {}),
    };
    const outcome = await commandAction.run(`${repoBase}/push-config`, body, "POST", { lockKey: pushConfigLockKey, actionKey: pushConfigLockKey });
    if (outcome.ok) {
      autoPushDirtyRef.current = false;
      setPushNotice(autoPushOnMerge ? "已开启：后续每次合入主分支都会自动推送到远端。" : "已关闭合入后自动推送。");
      pushConfigQuery.reload();
      void hub.refresh();
    }
  };

  const hasRemoteConfigured = Boolean(pushConfig?.repository_url || activeRepo?.repository_url);
  return {
    manualInput, setManualInput, repos, activeRepo, activeRepoId, setSelectedRepoId,
    revisions, credentials, pushes, pushConfig, loading, selected,
    panelMode, setPanelMode, sourceKind, setSourceKind, repoUrl, setRepoUrl,
    gitRef, setGitRef, targetBranch, setTargetBranch, remoteBranch, setRemoteBranch,
    forceWithLease, setForceWithLease, autoPushOnMerge,
    setAutoPushOnMergeUser: (checked: boolean) => { autoPushDirtyRef.current = true; setAutoPushOnMerge(checked); },
    sourcePrefix, setSourcePrefix, credentialId, setCredentialId,
    pushNotice, trackedOp, trackedStatus, setTrackedStatus,
    importing, fetching, pushing, savingPushConfig,
    actionError: commandAction.error, clearActionError: commandAction.clearError,
    listError: reposQuery.error || revisionsQuery.error,
    listRefreshError: reposQuery.refreshError || revisionsQuery.refreshError,
    importDisabledReason: hub.whyCannot("project.manage") ?? hub.whyCannot("resource.read"),
    canImport: sourceKind === "empty_repo" || !!repoUrl.trim(),
    hasRemoteConfigured,
    canFetch: Boolean(activeRepoId && gitRef.trim() && (hasRemoteConfigured || repoUrl.trim())),
    canPush: Boolean(activeRepoId && (hasRemoteConfigured || repoUrl.trim())),
    reloadAll, reloadCredentials: credentialsQuery.reload,
    handleUserChangeSource, openImportPanel, openFetchPanel, openPushPanel,
    handleImport, handleFetch, handlePush, handleSavePushConfig,
  };
}
