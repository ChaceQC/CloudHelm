import { useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { IconPlus, IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, SegmentedControl, StatusBadge } from "./Primitives";
import { DeploymentRequirementsPanel } from "./DeploymentRequirementsPanel";
import { shortenId } from "../lib/format";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import type {
  GitCredentialListView,
  GitCredentialView,
  GitPushConfigView,
  RepositoryListView,
  RepositoryView,
  SourceImportView,
  SourcePushListView,
  SourceRevisionListView,
  SourceRevisionView,
} from "../types";
import type { Hub } from "../useHub";

function cleanPrefix(raw: string): string {
  return raw.trim().replace(/^\/+|\/+$/g, "");
}

function shortBranch(ref?: string): string {
  return ref ? ref.replace(/^refs\/heads\//, "") : "main";
}

function originLabel(kind: string): string {
  if (kind === "empty_repo") return "空白仓库";
  if (kind === "git_fetch") return "拉取更新";
  if (kind === "merge") return "合入生成";
  return "Git 导入";
}

function repoName(repo: RepositoryView): string {
  const short = repo.repository_url?.replace(/\.git$/i, "").split("/").slice(-2).join("/");
  return short || repo.repository_id;
}

function CredentialPicker({
  hub,
  projectId,
  credentials,
  selectedId,
  onSelect,
  onReload,
  disabledReason,
}: {
  hub: Hub;
  projectId: string;
  credentials: GitCredentialView[];
  selectedId: string;
  onSelect: (id: string) => void;
  onReload: () => void;
  disabledReason?: string;
}) {
  const [creating, setCreating] = useState(false);
  const [kind, setKind] = useState<"https_basic" | "ssh_key">("https_basic");
  const [label, setLabel] = useState("");
  const [username, setUsername] = useState("");
  const [token, setToken] = useState("");
  const [privateKey, setPrivateKey] = useState("");
  const [knownHosts, setKnownHosts] = useState("");
  const [saving, setSaving] = useState(false);
  const [revokingId, setRevokingId] = useState("");
  const [credError, setCredError] = useState("");

  const activeCreds = credentials.filter(c => c.status === "active");

  const handleSave = async () => {
    setCredError("");
    setSaving(true);
    try {
      const body: Record<string, unknown> = kind === "https_basic"
        ? { kind, label: label.trim(), username: username.trim(), token }
        : {
            kind,
            label: label.trim(),
            private_key_pem: privateKey,
            ...(knownHosts.trim() ? { known_hosts: knownHosts.trim() } : {}),
          };
      const created = await hub.submitSecret<GitCredentialView>(
        `/api/projects/${encodeURIComponent(projectId)}/git-credentials`,
        body,
      );
      setLabel("");
      setUsername("");
      setToken("");
      setPrivateKey("");
      setKnownHosts("");
      setCreating(false);
      onSelect(created.credential_id);
      onReload();
    } catch (reason) {
      if (!sessionChanged(reason)) setCredError(codeOf(reason));
    } finally {
      setSaving(false);
    }
  };

  const handleRevoke = async (credentialId: string) => {
    setCredError("");
    setRevokingId(credentialId);
    try {
      await hub.submitSecret<GitCredentialView>(
        `/api/projects/${encodeURIComponent(projectId)}/git-credentials/${encodeURIComponent(credentialId)}/revoke`,
        {},
      );
      if (selectedId === credentialId) onSelect("");
      onReload();
    } catch (reason) {
      if (!sessionChanged(reason)) setCredError(codeOf(reason));
    } finally {
      setRevokingId("");
    }
  };

  const canSave = kind === "https_basic"
    ? !!(label.trim() && username.trim() && token)
    : !!(label.trim() && privateKey.trim());

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div className="ch-field">
        <div className="ch-field-label">
          <span>访问凭据（私有仓库可选）</span>
          <div style={{ display: "flex", gap: 6 }}>
            {selectedId && (
              <button
                type="button"
                className="ch-preset-btn"
                disabled={!!revokingId || !!disabledReason}
                onClick={() => void handleRevoke(selectedId)}
              >
                {revokingId === selectedId ? "撤销中…" : "撤销所选凭据"}
              </button>
            )}
            <button
              type="button"
              className="ch-preset-btn"
              onClick={() => { setCreating(v => !v); setCredError(""); }}
            >
              <IconPlus size={11} />
              <span>{creating ? "取消新增" : "新增凭据"}</span>
            </button>
          </div>
        </div>
        <select
          className="ch-select"
          value={selectedId}
          onChange={e => onSelect(e.target.value)}
        >
          <option value="">公开仓库（不使用凭据）</option>
          {activeCreds.map(cred => (
            <option key={cred.credential_id} value={cred.credential_id}>
              [{cred.kind === "ssh_key" ? "SSH" : "HTTPS"}] {cred.label} · {cred.key_hint}
            </option>
          ))}
        </select>
      </div>

      {creating && (
        <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          <SegmentedControl
            ariaLabel="凭据类型"
            value={kind}
            onChange={setKind}
            options={[
              { value: "https_basic", label: "HTTPS 账号 / Token" },
              { value: "ssh_key", label: "SSH 私钥" },
            ]}
          />
          <label className="ch-field">
            <span className="ch-field-label">凭据名称</span>
            <input
              className="ch-input"
              value={label}
              onChange={e => setLabel(e.target.value)}
              placeholder="例如 GitHub 只读 Token"
            />
          </label>
          {kind === "https_basic" ? (
            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">用户名</span>
                <input
                  className="ch-input ch-input-mono"
                  value={username}
                  onChange={e => setUsername(e.target.value)}
                  placeholder="git 或账号名"
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">访问令牌（Token）</span>
                <input
                  type="password"
                  className="ch-input ch-input-mono"
                  value={token}
                  onChange={e => setToken(e.target.value)}
                  placeholder="加密存储，提交后不再回显"
                />
              </label>
            </div>
          ) : (
            <>
              <label className="ch-field">
                <span className="ch-field-label">SSH 私钥（PEM）</span>
                <textarea
                  className="ch-textarea ch-input-mono"
                  rows={4}
                  value={privateKey}
                  onChange={e => setPrivateKey(e.target.value)}
                  placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">known_hosts（可选，填写后强制校验主机指纹）</span>
                <textarea
                  className="ch-textarea ch-input-mono"
                  rows={2}
                  value={knownHosts}
                  onChange={e => setKnownHosts(e.target.value)}
                  placeholder="github.com ssh-ed25519 AAAAC3..."
                />
              </label>
            </>
          )}
          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setCreating(false)} disabled={saving}>
              取消
            </button>
            <ActionButton
              type="button"
              size="sm"
              variant="primary"
              disabled={saving || !!disabledReason || !canSave}
              disabledReason={disabledReason ?? (!canSave ? "请填写完整凭据信息" : undefined)}
              onClick={() => void handleSave()}
            >
              {saving ? "保存中…" : "加密保存凭据"}
            </ActionButton>
          </div>
        </div>
      )}
      {credError && <ErrorNotice code={credError} prefix="保存或撤销凭据失败" />}
    </div>
  );
}

export function SourceImportSelector({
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
  const [panelMode, setPanelMode] = useState<"closed" | "import" | "fetch" | "push">("closed");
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

  const handleImport = async () => {
    if (importing) return;
    const route = `${projectBase}/repositories`;
    const body: Record<string, unknown> = {
      expected_project_revision: projectRevision,
      source_kind: sourceKind,
      target_branch: targetBranch.trim() || "refs/heads/main",
      source_prefix: cleanPrefix(sourcePrefix),
    };
    if (sourceKind === "git_url") {
      body.repository_url = repoUrl.trim();
      body.git_ref = gitRef.trim() || "main";
      if (credentialId) body.credential_id = credentialId;
    }
    const outcome = await commandAction.run(route, body, "POST", {
      lockKey: importLockKey,
      actionKey: importLockKey,
    });
    if (outcome.ok) {
      setPanelMode("closed");
      setRepoUrl("");
      const res = outcome.receipt?.result;
      const opId = typeof res?.operation_id === "string" ? res.operation_id : "";
      const repId = typeof res?.repository_id === "string" ? res.repository_id : "";
      if (opId && repId) {
        setTrackedOp({ repositoryId: repId, operationId: opId });
        setTrackedStatus(null);
      }
      reposQuery.reload();
    }
  };

  const handleFetch = async () => {
    if (fetching || !repoBase || !activeRepoId) return;
    const route = `${repoBase}/fetches`;
    const body: Record<string, unknown> = {
      expected_project_revision: projectRevision,
      git_ref: gitRef.trim() || "main",
    };
    if (targetBranch.trim()) body.target_branch = targetBranch.trim();
    if (repoUrl.trim()) body.repository_url = repoUrl.trim();
    if (credentialId) body.credential_id = credentialId;
    const outcome = await commandAction.run(route, body, "POST", {
      lockKey: fetchLockKey,
      actionKey: fetchLockKey,
    });
    if (outcome.ok) {
      setPanelMode("closed");
      const res = outcome.receipt?.result;
      const opId = typeof res?.operation_id === "string" ? res.operation_id : "";
      if (opId) {
        setTrackedOp({ repositoryId: activeRepoId, operationId: opId });
        setTrackedStatus(null);
      }
      reposQuery.reload();
      revisionsQuery.reload();
    }
  };

  const effectiveProjectRev = Math.max(projectRevision, pushConfig?.project_revision ?? 0);

  const handlePush = async () => {
    if (pushing || !repoBase) return;
    setPushNotice("");
    const route = `${repoBase}/pushes`;
    const body: Record<string, unknown> = {
      expected_project_revision: effectiveProjectRev,
      force_with_lease: forceWithLease,
    };
    if (targetBranch.trim()) body.source_branch = targetBranch.trim();
    if (remoteBranch.trim()) body.remote_branch = remoteBranch.trim();
    if (repoUrl.trim()) body.repository_url = repoUrl.trim();
    if (credentialId) body.credential_id = credentialId;
    const outcome = await commandAction.run(route, body, "POST", {
      lockKey: pushLockKey,
      actionKey: pushLockKey,
    });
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
    const route = `${repoBase}/push-config`;
    const body: Record<string, unknown> = {
      expected_project_revision: effectiveProjectRev,
      auto_push_on_merge: autoPushOnMerge,
    };
    if (remoteBranch.trim()) body.remote_branch = remoteBranch.trim();
    if (repoUrl.trim()) body.repository_url = repoUrl.trim();
    if (credentialId) body.credential_id = credentialId;
    const outcome = await commandAction.run(route, body, "POST", {
      lockKey: pushConfigLockKey,
      actionKey: pushConfigLockKey,
    });
    if (outcome.ok) {
      autoPushDirtyRef.current = false;
      setPushNotice(autoPushOnMerge ? "已开启：后续每次合入主分支都会自动推送到远端。" : "已关闭合入后自动推送。");
      pushConfigQuery.reload();
      void hub.refresh();
    }
  };

  const actionError = commandAction.error;
  const listError = reposQuery.error || revisionsQuery.error;
  const listRefreshError = reposQuery.refreshError || revisionsQuery.refreshError;

  const importDisabledReason = hub.whyCannot("project.manage") ?? hub.whyCannot("resource.read");
  const canImport = sourceKind === "empty_repo" || !!repoUrl.trim();
  const hasRemoteConfigured = Boolean(pushConfig?.repository_url || activeRepo?.repository_url);
  const canFetch = Boolean(activeRepoId && gitRef.trim() && (hasRemoteConfigured || repoUrl.trim()));
  const canPush = Boolean(activeRepoId && (hasRemoteConfigured || repoUrl.trim()));

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      {repos && repos.length > 1 && (
        <label className="ch-field">
          <span className="ch-field-label">代码仓库</span>
          <select
            className="ch-select ch-input-mono"
            value={activeRepoId}
            onChange={e => setSelectedRepoId(e.target.value)}
          >
            {repos.map(repo => (
              <option key={repo.repository_id} value={repo.repository_id}>
                {repoName(repo)} · {shortBranch(repo.target_branch)}
                {repo.subdirectory ? ` · ${repo.subdirectory}` : ""}
              </option>
            ))}
          </select>
        </label>
      )}

      <div className="ch-field">
        <div className="ch-field-label">
          <span>已登记源码版本</span>
          <div style={{ display: "flex", gap: 6 }}>
            <button type="button" className="ch-preset-btn" onClick={() => setManualInput(v => !v)}>
              {manualInput ? "切回下拉选择" : "手动输入 ID"}
            </button>
            <button type="button" className="ch-preset-btn" disabled={loading} onClick={reloadAll}>
              <IconRefresh size={11} />
              <span>{loading ? "刷新中…" : "刷新"}</span>
            </button>
            {activeRepo ? (
              <>
                <button
                  type="button"
                  className={`ch-preset-btn ${panelMode === "fetch" ? "active" : ""}`}
                  onClick={openFetchPanel}
                >
                  <IconRefresh size={11} />
                  <span>{panelMode === "fetch" ? "收起拉取" : "拉取更新"}</span>
                </button>
                <button
                  type="button"
                  className={`ch-preset-btn ${panelMode === "push" ? "active" : ""}`}
                  onClick={openPushPanel}
                >
                  <span>
                    {panelMode === "push"
                      ? "收起推送"
                      : pushConfig?.auto_push_on_merge
                        ? "推送到远端 · 自动"
                        : "推送到远端"}
                  </span>
                </button>
              </>
            ) : (
              <button
                type="button"
                className="ch-preset-btn active"
                onClick={() => { setPanelMode(panelMode === "import" ? "closed" : "import"); commandAction.clearError(); }}
              >
                <IconPlus size={11} />
                <span>{panelMode === "import" ? "收起接入" : "接入代码仓库"}</span>
              </button>
            )}
          </div>
        </div>

        {!manualInput && revisions.length > 0 ? (
          <select
            className="ch-select ch-input-mono"
            value={sourceId}
            onChange={e => handleUserChangeSource(e.target.value)}
            required
          >
            <option value="">请选择已登记的源码版本…</option>
            {revisions.map(item => {
              const branch = shortBranch(item.branch);
              const prefix = item.subdirectory ? ` · ${item.subdirectory}` : "";
              const subj = item.commit_summary?.subject ? ` · ${item.commit_summary.subject.slice(0, 36)}` : "";
              return (
                <option key={item.source_revision_id} value={item.source_revision_id}>
                  {originLabel(item.origin_kind)} · {branch}{prefix} · {item.commit_sha.slice(0, 8)}{subj}
                </option>
              );
            })}
          </select>
        ) : (
          <input
            className="ch-input ch-input-mono"
            value={sourceId}
            onChange={e => handleUserChangeSource(e.target.value)}
            required
            maxLength={160}
            placeholder={!activeRepo ? "当前尚无已登记仓库，请点击右上方「接入代码仓库」" : "例如 srev-..."}
          />
        )}
      </div>

      {listError && <ErrorNotice code={listError} prefix="查询代码仓库或源码版本失败" />}
      {listRefreshError && (
        <ErrorNotice
          tone="warn"
          code={listRefreshError}
          prefix="后台刷新源码版本失败（仍显示上次结果）"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadAll}>重试</button>}
        />
      )}
      {repos && !listError && repos.length === 0 && !trackedOp && panelMode === "closed" && (
        <Callout tone="warn" title="当前项目还没有代码仓库" action={
          <ActionButton type="button" size="sm" variant="primary"
            disabled={!!importDisabledReason} disabledReason={importDisabledReason}
            onClick={() => { setPanelMode("import"); commandAction.clearError(); }}>
            接入代码仓库
          </ActionButton>
        }>
          可导入现有 Git 仓库（HTTPS 或 SSH），或直接初始化空白仓库开始开发。
        </Callout>
      )}
      {manualInput && sourceId && !selected && (
        <span className="ch-field-hint">未找到匹配的已登记源码版本，请核对版本编号或刷新列表。</span>
      )}

      <DeploymentRequirementsPanel
        key={JSON.stringify([hub.generation, projectId, activeRepoId])}
        hub={hub}
        projectId={projectId}
        sourceRevisionId={sourceId.trim()}
        revision={selected}
        revisions={revisions}
      />

      {trackedOp && (
        <Callout tone="info" title="源码导入或拉取正在后台执行（自动轮询中）">
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 4 }}>
            <StatusBadge value="accepted" label="后台执行中" />
            <span className="ch-code-tag">{shortenId(trackedOp.operationId, 14, 6)}</span>
          </div>
        </Callout>
      )}
      {trackedStatus?.state === "failed" && (
        <ErrorNotice
          tone="warn"
          code={trackedStatus.code}
          prefix={`最近源码操作 ${shortenId(trackedStatus.operation_id, 14, 6)} 未成功`}
          action={
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setTrackedStatus(null)}>
              关闭
            </button>
          }
        />
      )}

      {panelMode === "import" && (
        <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <SegmentedControl
            ariaLabel="源码接入方式"
            value={sourceKind}
            onChange={next => { setSourceKind(next); commandAction.clearError(); }}
            options={[
              { value: "git_url", label: "Git 仓库导入" },
              { value: "empty_repo", label: "空白仓库初始化" },
            ]}
          />

          {sourceKind === "git_url" && (
            <>
              <div className="ch-form-row">
                <label className="ch-field">
                  <span className="ch-field-label">Git 仓库地址（HTTPS / SSH）</span>
                  <input
                    className="ch-input ch-input-mono"
                    value={repoUrl}
                    onChange={e => setRepoUrl(e.target.value)}
                    placeholder="https://github.com/org/repo.git 或 git@github.com:org/repo.git"
                  />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">远端分支 / 标签</span>
                  <input
                    className="ch-input ch-input-mono"
                    value={gitRef}
                    onChange={e => setGitRef(e.target.value)}
                    placeholder="main"
                  />
                </label>
              </div>
              <CredentialPicker
                hub={hub}
                projectId={projectId}
                credentials={credentials}
                selectedId={credentialId}
                onSelect={setCredentialId}
                onReload={credentialsQuery.reload}
                disabledReason={importDisabledReason}
              />
            </>
          )}

          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">托管目标分支（可选）</span>
              <input
                className="ch-input ch-input-mono"
                value={targetBranch}
                onChange={e => setTargetBranch(e.target.value)}
                placeholder="默认 main，可填 develop 等分支名"
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">子目录前缀（Monorepo 可选）</span>
              <input
                className="ch-input ch-input-mono"
                value={sourcePrefix}
                onChange={e => setSourcePrefix(e.target.value)}
                placeholder="留空表示仓库根目录，如 apps/web"
              />
            </label>
          </div>

          {actionError && <ErrorNotice code={actionError} prefix="提交源码操作失败" />}

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setPanelMode("closed")} disabled={importing}>
              收起
            </button>
            <ActionButton
              type="button"
              size="sm"
              variant="primary"
              disabled={importing || !!importDisabledReason || !canImport}
              disabledReason={importDisabledReason ?? (!canImport ? "请填写 Git 仓库地址" : undefined)}
              onClick={() => void handleImport()}
            >
              {importing ? "正在提交…" : sourceKind === "empty_repo" ? "初始化空白仓库" : "导入该 Git 仓库"}
            </ActionButton>
          </div>
        </div>
      )}

      {panelMode === "fetch" && (
        <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">拉取远端分支 / 引用</span>
              <input
                className="ch-input ch-input-mono"
                value={gitRef}
                onChange={e => setGitRef(e.target.value)}
                placeholder="main"
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">更新目标分支（可选）</span>
              <input
                className="ch-input ch-input-mono"
                value={targetBranch}
                onChange={e => setTargetBranch(e.target.value)}
                placeholder={`留空沿用当前分支（${shortBranch(activeRepo?.target_branch)}）`}
              />
            </label>
          </div>

          <label className="ch-field">
            <span className="ch-field-label">
              {hasRemoteConfigured ? "远端地址（可选，留空沿用当前地址）" : "远端 Git 地址（首次从空白仓库拉取需填写）"}
            </span>
            <input
              className="ch-input ch-input-mono"
              value={repoUrl}
              onChange={e => setRepoUrl(e.target.value)}
              placeholder={activeRepo?.repository_url || "https://github.com/org/repo.git 或 git@github.com:org/repo.git"}
            />
          </label>

          <CredentialPicker
            hub={hub}
            projectId={projectId}
            credentials={credentials}
            selectedId={credentialId}
            onSelect={setCredentialId}
            onReload={credentialsQuery.reload}
            disabledReason={importDisabledReason}
          />

          {actionError && <ErrorNotice code={actionError} prefix="提交源码操作失败" />}

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setPanelMode("closed")} disabled={fetching}>
              收起
            </button>
            <ActionButton
              type="button"
              size="sm"
              variant="primary"
              disabled={fetching || !!importDisabledReason || !canFetch}
              disabledReason={importDisabledReason ?? (!canFetch ? "请填写远端分支和仓库地址" : undefined)}
              onClick={() => void handleFetch()}
            >
              {fetching ? "正在提交拉取…" : "拉取远端最新提交"}
            </ActionButton>
          </div>
        </div>
      )}

      {panelMode === "push" && (
        <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">本地托管分支（可选）</span>
              <input
                className="ch-input ch-input-mono"
                value={targetBranch}
                onChange={e => setTargetBranch(e.target.value)}
                placeholder={`留空推送当前主分支（${shortBranch(activeRepo?.target_branch)}）`}
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">远端目标分支</span>
              <input
                className="ch-input ch-input-mono"
                value={remoteBranch}
                onChange={e => setRemoteBranch(e.target.value)}
                placeholder="main"
              />
            </label>
          </div>

          <label className="ch-field">
            <span className="ch-field-label">
              {hasRemoteConfigured ? "远端地址（留空沿用当前地址）" : "远端 Git 地址（HTTPS / SSH）"}
            </span>
            <input
              className="ch-input ch-input-mono"
              value={repoUrl}
              onChange={e => setRepoUrl(e.target.value)}
              placeholder={pushConfig?.repository_url || activeRepo?.repository_url || "https://github.com/org/repo.git 或 git@github.com:org/repo.git"}
            />
          </label>

          <CredentialPicker
            hub={hub}
            projectId={projectId}
            credentials={credentials}
            selectedId={credentialId}
            onSelect={setCredentialId}
            onReload={credentialsQuery.reload}
            disabledReason={importDisabledReason}
          />

          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={autoPushOnMerge}
                onChange={e => {
                  autoPushDirtyRef.current = true;
                  setAutoPushOnMerge(e.target.checked);
                }}
              />
              <span>合并到主分支后自动推送到远端（后续 Agent 完成合入自动同步）</span>
            </label>
            <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12, cursor: "pointer" }}>
              <input
                type="checkbox"
                checked={forceWithLease}
                onChange={e => setForceWithLease(e.target.checked)}
              />
              <span>使用 <code className="ch-code-inline">--force-with-lease</code> 安全覆盖（仅在远端历史分叉且确认安全时勾选）</span>
            </label>
          </div>

          {pushNotice && <Callout tone="info">{pushNotice}</Callout>}
          {actionError && <ErrorNotice code={actionError} prefix="远端推送失败" />}

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, flexWrap: "wrap" }}>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setPanelMode("closed")} disabled={pushing || savingPushConfig}>
              收起
            </button>
            <ActionButton
              type="button"
              size="sm"
              disabled={savingPushConfig || pushing || !!importDisabledReason || (autoPushOnMerge && !canPush)}
              disabledReason={importDisabledReason ?? (autoPushOnMerge && !canPush ? "请先填写远端 Git 地址" : undefined)}
              onClick={() => void handleSavePushConfig()}
            >
              {savingPushConfig ? "保存中…" : "保存自动推送设置"}
            </ActionButton>
            <ActionButton
              type="button"
              size="sm"
              variant="primary"
              disabled={pushing || savingPushConfig || !!importDisabledReason || !canPush}
              disabledReason={importDisabledReason ?? (!canPush ? "请先填写远端 Git 地址" : undefined)}
              onClick={() => void handlePush()}
            >
              {pushing ? "正在提交推送…" : "立即推送到远端"}
            </ActionButton>
          </div>

          {pushes.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 4 }}>
              <span className="ch-field-label">最近推送记录</span>
              {pushes.slice(0, 5).map(item => (
                <div
                  key={item.operation_id}
                  style={{
                    display: "flex", flexDirection: "column", gap: 4,
                    padding: "6px 8px", borderRadius: 6, border: "1px solid var(--border-subtle)",
                    fontSize: 12,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <StatusBadge
                      value={item.state === "pushed" ? "completed" : item.state === "failed" ? "failed" : "accepted"}
                      label={item.state === "pushed" ? "已推送" : item.state === "failed" ? "失败" : "推送中"}
                    />
                    <span className="ch-muted">{item.trigger === "auto_merge" ? "合入自动" : "手动"}</span>
                    <span className="ch-code-tag">{shortBranch(item.source_branch)} → {item.remote_branch}</span>
                    {item.pushed_commit && <span className="ch-code-tag">{item.pushed_commit.slice(0, 8)}</span>}
                  </div>
                  {item.state === "failed" && (
                    <span style={{ color: "var(--danger-fg)", wordBreak: "break-word" }}>
                      {item.code}{item.detail ? `：${item.detail}` : ""}
                    </span>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {panelMode === "closed" && actionError && <ErrorNotice code={actionError} prefix="提交源码操作失败" />}
    </div>
  );
}
