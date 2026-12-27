import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import { formatRelativeTime, shortenId } from "../lib/format";
import { useHubTime } from "../lib/hubTime";
import type {
  BuildPlatform, ComposeNetworkSpec, EnvironmentConfigFileListView,
  EnvironmentConfigFileRef, EnvironmentConfigFileView, EnvironmentConfigPreview, EnvironmentListView,
  EnvironmentSecretListView, EnvironmentSecretView, EnvironmentView, Json, PrepareDeploymentResult,
  RegistryCredentialListView, RegistryCredentialView, RegistryImageSource, ReleasePage,
  ReleaseSummaryItem, ResourceVector,
} from "../types";
import type { Hub } from "../useHub";
import {
  type ConfigFileSlotSpec, DeliveryConfigFields, type ParamSlotSpec, type SecretSlotSpec,
} from "./DeliveryConfigFields";
import {
  DeploymentResourceFields,
  meetsMinimumResources,
  resolveDefaultResources,
} from "./DeploymentResourceFields";
import { IconChevronDown, IconPlus, IconRocket } from "./Icons";
import { MissingConfigForm } from "./MissingConfigForm";
import { ModalShell } from "./ModalShell";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge } from "./Primitives";

export interface RegistrySourceDraft {
  role: string;
  registry_host: string;
  repository: string;
  manifest_digest: string;
  config_digest: string;
  platform: BuildPlatform;
  credential_id: string;
}

export interface ReleaseArtifactMeta {
  role?: string;
  manifest_digest?: string;
  config_digest?: string;
  platform?: BuildPlatform;
}

export type RegistryImageSourceDraftPayload = Omit<RegistryImageSource, "max_bytes" | "archive_layout" | "credential_id"> & {
  credential_id?: string | null;
};

export function normalizeRegistrySources(rows: RegistrySourceDraft[]): RegistryImageSourceDraftPayload[] {
  const seen = new Set<string>();
  const result: RegistryImageSourceDraftPayload[] = [];
  for (const row of rows) {
    const role = row.role.trim();
    const registry_host = row.registry_host.trim();
    const repository = row.repository.trim();
    const manifest_digest = row.manifest_digest.trim();
    const config_digest = row.config_digest.trim();
    const credential_id = row.credential_id.trim();
    if (!role || !registry_host || !repository || !manifest_digest || !config_digest || seen.has(role)) {
      throw new Error("deployment_registry_source_invalid");
    }
    seen.add(role);
    result.push({
      role,
      registry_host,
      repository,
      manifest_digest,
      config_digest,
      platform: row.platform,
      ...(credential_id ? { credential_id } : {}),
    });
  }
  return result;
}

export function ReleaseNetworksSummary({ networks }: { networks: Record<string, ComposeNetworkSpec> }) {
  const entries = Object.entries(networks);
  if (entries.length === 0) return null;
  const hasEgress = entries.some(([, net]) => net.egress === "allowed" || net.internal === false);
  return (
    <div className="ch-card-subtle" style={{ gap: 6, fontSize: 12 }}>
      <div className="ch-section-head">
        <strong>网络与外网访问策略</strong>
        <StatusBadge
          value={hasEgress ? "waiting" : "idle"}
          label={hasEgress ? "包含外网出站网络" : "全部仅内网隔离"}
        />
      </div>
      <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
        {entries.map(([name, net]) => {
          const allowed = net.egress === "allowed" || net.internal === false;
          return (
            <span key={name} className="ch-code-inline">
              {name} · {allowed ? "允许访问外网" : "仅内网"}
            </span>
          );
        })}
      </div>
      {hasEgress && (
        <span className="ch-muted">该版本声明了外网出站网络，部署后对应服务可访问外部地址。</span>
      )}
    </div>
  );
}

export function RegistrySourcesEditor({
  services,
  artifacts = [],
  defaultPlatform,
  credentials,
  rows,
  setRows,
  disabled = false,
}: {
  services: string[];
  artifacts?: ReleaseArtifactMeta[];
  defaultPlatform: BuildPlatform;
  credentials: RegistryCredentialView[];
  rows: RegistrySourceDraft[];
  setRows: React.Dispatch<React.SetStateAction<RegistrySourceDraft[]>>;
  disabled?: boolean;
}) {
  const activeCredentials = credentials.filter(c => c.status === "active" && !c.revoked_at);

  const addRow = () => {
    const used = new Set(rows.map(r => r.role));
    const nextRole = services.find(s => !used.has(s)) ?? services[0] ?? "";
    const matched = artifacts.find(a => a.role === nextRole);
    setRows(prev => [
      ...prev,
      {
        role: nextRole,
        registry_host: "",
        repository: "",
        manifest_digest: matched?.manifest_digest ?? "",
        config_digest: matched?.config_digest ?? "",
        platform: matched?.platform ?? defaultPlatform,
        credential_id: "",
      },
    ]);
  };

  const updateRow = (index: number, patch: Partial<RegistrySourceDraft>) => {
    setRows(prev => prev.map((item, idx) => (idx === index ? { ...item, ...patch } : item)));
  };

  const removeRow = (index: number) => {
    setRows(prev => prev.filter((_, idx) => idx !== index));
  };

  return (
    <details className="ch-disclosure" open={rows.length > 0}>
      <summary>
        <span>Registry 镜像源覆盖（可选{rows.length > 0 ? ` · 已配置 ${rows.length} 项` : ""}）</span>
        <IconChevronDown size={13} />
      </summary>
      <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
        <div className="ch-section-head">
          <span className="ch-muted" style={{ fontSize: 12 }}>
            指定服务从容器 Registry 按不可变摘要拉取镜像，未配置的服务仍使用归档交付。
          </span>
          <button type="button" className="ch-btn ch-btn-sm" disabled={disabled} onClick={addRow}>
            <IconPlus size={12} />
            <span>添加服务覆盖</span>
          </button>
        </div>

        {rows.map((row, idx) => (
          <div key={idx} className="ch-card-subtle" style={{ gap: 8 }}>
            <div className="ch-section-head">
              <strong style={{ fontSize: 12 }}>镜像源 #{idx + 1}</strong>
              <button type="button" className="ch-btn ch-btn-sm" disabled={disabled} onClick={() => removeRow(idx)}>
                移除
              </button>
            </div>
            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">目标服务</span>
                {services.length > 0 ? (
                  <select
                    className="ch-select ch-input-mono"
                    value={row.role}
                    disabled={disabled}
                    onChange={e => {
                      const nextRole = e.target.value;
                      const matched = artifacts.find(a => a.role === nextRole);
                      updateRow(idx, {
                        role: nextRole,
                        manifest_digest: row.manifest_digest || matched?.manifest_digest || "",
                        config_digest: row.config_digest || matched?.config_digest || "",
                        platform: matched?.platform ?? row.platform,
                      });
                    }}
                    required
                  >
                    <option value="">选择服务</option>
                    {services.map(svc => <option key={svc} value={svc}>{svc}</option>)}
                  </select>
                ) : (
                  <input
                    className="ch-input ch-input-mono"
                    value={row.role}
                    disabled={disabled}
                    onChange={e => updateRow(idx, { role: e.target.value })}
                    placeholder="例如 api"
                    required
                  />
                )}
              </label>
              <label className="ch-field">
                <span className="ch-field-label">目标架构</span>
                <select
                  className="ch-select ch-input-mono"
                  value={row.platform}
                  disabled={disabled}
                  onChange={e => updateRow(idx, { platform: e.target.value as BuildPlatform })}
                >
                  <option value="linux/amd64">linux/amd64</option>
                  <option value="linux/arm64">linux/arm64</option>
                </select>
              </label>
            </div>

            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">Registry 地址</span>
                <input
                  className="ch-input ch-input-mono"
                  value={row.registry_host}
                  disabled={disabled}
                  onChange={e => updateRow(idx, { registry_host: e.target.value })}
                  placeholder="例如 ghcr.io / harbor.example.com"
                  required
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">镜像仓库路径</span>
                <input
                  className="ch-input ch-input-mono"
                  value={row.repository}
                  disabled={disabled}
                  onChange={e => updateRow(idx, { repository: e.target.value })}
                  placeholder="例如 org/service"
                  required
                />
              </label>
            </div>

            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">Manifest 摘要</span>
                <input
                  className="ch-input ch-input-mono"
                  value={row.manifest_digest}
                  disabled={disabled}
                  onChange={e => updateRow(idx, { manifest_digest: e.target.value })}
                  placeholder="sha256:..."
                  required
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">Config 摘要</span>
                <input
                  className="ch-input ch-input-mono"
                  value={row.config_digest}
                  disabled={disabled}
                  onChange={e => updateRow(idx, { config_digest: e.target.value })}
                  placeholder="sha256:..."
                  required
                />
              </label>
            </div>

            <label className="ch-field">
              <span className="ch-field-label">拉取凭据</span>
              <select
                className="ch-select ch-input-mono"
                value={row.credential_id}
                disabled={disabled}
                onChange={e => {
                  const credId = e.target.value;
                  const cred = activeCredentials.find(c => c.credential_id === credId);
                  updateRow(idx, {
                    credential_id: credId,
                    registry_host: row.registry_host || cred?.registry_host || "",
                  });
                }}
              >
                <option value="">匿名拉取（公开镜像）</option>
                {activeCredentials.map(c => (
                  <option key={c.credential_id} value={c.credential_id}>
                    {c.name} ({c.registry_host} · {c.auth_kind})
                  </option>
                ))}
              </select>
            </label>
          </div>
        ))}
      </div>
    </details>
  );
}

function formatReleaseOptionText(
  rel: ReleaseSummaryItem,
  nowMs: number,
): string {
  const seq = rel.sequence_number != null ? `#${rel.sequence_number}` : "";
  const shortCommit = rel.commit_sha ? rel.commit_sha.slice(0, 8) : "";
  const srcRev = rel.source_revision_id ?? "";
  const fallback = !rel.task_id
    ? `源码提交 ${shortCommit || (srcRev ? shortenId(srcRev, 10) : shortenId(rel.object_id, 12, 6))}`
    : shortenId(rel.object_id, 12, 6);
  const title = rel.task_title || fallback;
  const relTime = rel.created_at ? formatRelativeTime(rel.created_at, nowMs)?.text : "";
  const statusTag = rel.revoked_at ? "[已撤销] " : rel.valid === false ? "[已失效] " : "";
  const parts = [`${statusTag}${seq ? `${seq} ${title}` : title}`];
  if (shortCommit) parts.push(shortCommit);
  if (relTime) parts.push(relTime);
  return parts.join(" · ");
}

export function CreatePlanModal({
  hub,
  initialBindingId,
  initialReleaseId,
  onPlanned,
  close,
}: {
  hub: Hub;
  initialBindingId?: string;
  initialReleaseId?: string;
  onPlanned?: (planId: string) => void;
  close: () => void;
}) {
  const project = hub.project;
  const projectId = project?.project_id ?? "";
  const canRead = hub.availableActions.includes("resource.read");
  const environments = hub.environments;
  const nowMs = useHubTime(60_000);

  const [serverReleases, setServerReleases] = useState<ReleaseSummaryItem[]>([]);
  const [envDetails, setEnvDetails] = useState<EnvironmentView[]>([]);
  const [loadingReleases, setLoadingReleases] = useState(false);
  const [releasesError, setReleasesError] = useState("");
  const [releaseDetail, setReleaseDetail] = useState<Json | null>(null);
  const [registryCredentials, setRegistryCredentials] = useState<RegistryCredentialView[]>([]);
  const initialBinding = initialBindingId || environments[0]?.binding_id || "";
  const [bindingId, setBindingId] = useState(initialBinding);
  const [resourceDraft, setResourceDraft] = useState<ResourceVector | null>(null);
  const [releaseId, setReleaseId] = useState(initialReleaseId ?? "");
  const [releaseTouched, setReleaseTouched] = useState(false);
  const [allowDatabaseRestart, setAllowDatabaseRestart] = useState(false);
  const [registryRows, setRegistryRows] = useState<RegistrySourceDraft[]>([]);
  const userSelectedRelease = useRef(Boolean(initialReleaseId));
  const [submitting, setSubmitting] = useState(false);
  const [savingConfig, setSavingConfig] = useState(false);
  const [error, setError] = useState("");
  const [configNotice, setConfigNotice] = useState("");
  const [missingResult, setMissingResult] = useState<PrepareDeploymentResult | null>(null);

  // 逐服务配置预览与可编辑草稿（建计划前即可预览并主动修改参数、切换密钥或卸下可选文件）
  const [configPreview, setConfigPreview] = useState<EnvironmentConfigPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [hubSecrets, setHubSecrets] = useState<EnvironmentSecretView[]>([]);
  const [hubConfigFiles, setHubConfigFiles] = useState<EnvironmentConfigFileView[]>([]);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [secretValues, setSecretValues] = useState<Record<string, string>>({});
  const [configFileValues, setConfigFileValues] = useState<Record<string, EnvironmentConfigFileRef>>({});
  const [clearConfigFiles, setClearConfigFiles] = useState<string[]>([]);
  const [configTouched, setConfigTouched] = useState(false);
  const [configExpanded, setConfigExpanded] = useState(false);
  const [adoptedConfigRevisionId, setAdoptedConfigRevisionId] = useState<string | null>(null);
  const [previewReload, setPreviewReload] = useState(0);

  useEffect(() => {
    if (!initialReleaseId) return;
    userSelectedRelease.current = true;
    setReleaseId(initialReleaseId);
  }, [initialReleaseId]);

  useEffect(() => {
    if (!projectId || !hub.generation || !canRead) {
      setServerReleases([]);
      setEnvDetails([]);
      setRegistryCredentials([]);
      setLoadingReleases(false);
      setReleasesError("");
      return;
    }
    let active = true;
    const projectBase = `/api/projects/${encodeURIComponent(projectId)}`;
    setLoadingReleases(true);
    setReleasesError("");
    void hub.query<ReleasePage>(`${projectBase}/releases?limit=100`, () => active)
      .then(data => {
        if (!active) return;
        const items = data.items ?? [];
        setServerReleases(items);
        if (!userSelectedRelease.current) {
          const preferred = items.find(rel => rel.valid !== false && !rel.revoked_at) ?? items[0];
          setReleaseId(preferred?.object_id ?? "");
        }
      })
      .catch(reason => {
        if (!active || sessionChanged(reason)) return;
        setReleasesError(codeOf(reason));
      })
      .finally(() => {
        if (active) setLoadingReleases(false);
      });
    void hub.query<EnvironmentListView>(`${projectBase}/environments`, () => active)
      .then(data => { if (active) setEnvDetails(data.items); })
      .catch(() => { if (active) setEnvDetails([]); });
    void hub.query<RegistryCredentialListView>(`${projectBase}/registry-credentials`, () => active)
      .then(data => { if (active) setRegistryCredentials(data.items); })
      .catch(() => { if (active) setRegistryCredentials([]); });
    return () => { active = false; };
  }, [projectId, hub.generation, canRead]);

  const envDetailMap = useMemo(
    () => new Map(envDetails.map(item => [item.object_id, item])),
    [envDetails],
  );
  const environment = envDetailMap.get(bindingId);
  const effectiveRecommended = missingResult?.recommended_resources ?? configPreview?.recommended_resources ?? null;
  const effectiveMinimum = missingResult?.minimum_resources ?? configPreview?.minimum_resources ?? null;
  const resolvedResources = useMemo(
    () => resolveDefaultResources({
      draft: resourceDraft,
      saved: missingResult?.resources ?? configPreview?.resources ?? environment?.resources ?? null,
      recommended: effectiveRecommended,
      minimum: effectiveMinimum,
      missingResources: missingResult?.missing_resources ?? configPreview?.missing_resources,
    }),
    [
      resourceDraft,
      missingResult?.resources,
      missingResult?.missing_resources,
      configPreview?.resources,
      configPreview?.missing_resources,
      environment?.resources,
      effectiveRecommended,
      effectiveMinimum,
    ],
  );
  const resources = resolvedResources.value;

  const selectedReleaseItem = useMemo(
    () => serverReleases.find(rel => rel.object_id === releaseId) ?? null,
    [serverReleases, releaseId],
  );

  useEffect(() => {
    setParamValues({});
    setSecretValues({});
    setConfigFileValues({});
    setClearConfigFiles([]);
    setConfigTouched(false);
    setAdoptedConfigRevisionId(null);
    setConfigNotice("");
    setConfigPreview(null);
    setPreviewError("");
  }, [bindingId, releaseId]);

  useEffect(() => {
    if (!projectId || !bindingId || !canRead) {
      setHubSecrets([]);
      setHubConfigFiles([]);
      return;
    }
    let active = true;
    const base = `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}`;
    void hub.query<EnvironmentSecretListView>(`${base}/secrets`, () => active)
      .then(data => { if (active) setHubSecrets(data.items); })
      .catch(() => { if (active) setHubSecrets([]); });
    void hub.query<EnvironmentConfigFileListView>(`${base}/config-files`, () => active)
      .then(data => { if (active) setHubConfigFiles(data.items); })
      .catch(() => { if (active) setHubConfigFiles([]); });
    return () => { active = false; };
  }, [projectId, bindingId, canRead, previewReload]);

  useEffect(() => {
    if (!projectId || !bindingId || !releaseId || !canRead) {
      setConfigPreview(null);
      setPreviewLoading(false);
      setPreviewError("");
      return;
    }
    let active = true;
    setPreviewLoading(true);
    setPreviewError("");
    const query = new URLSearchParams({ release_id: releaseId });
    const route = `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}/config-preview?${query.toString()}`;
    void hub.query<EnvironmentConfigPreview>(route, () => active)
      .then(data => {
        if (!active) return;
        setConfigPreview(data);
        if (!data.compatible || data.missing_resources) {
          setConfigExpanded(true);
        }
      })
      .catch(reason => {
        if (!active || sessionChanged(reason)) return;
        setPreviewError(codeOf(reason));
        setConfigPreview(null);
      })
      .finally(() => {
        if (active) setPreviewLoading(false);
      });
    return () => { active = false; };
  }, [projectId, bindingId, releaseId, canRead, previewReload]);

  useEffect(() => {
    if (!configPreview || configTouched) return;
    if (configPreview.binding_id !== bindingId || configPreview.release_id !== releaseId) return;
    const nextParams: Record<string, string> = {};
    const nextSecrets: Record<string, string> = {};
    const nextFiles: Record<string, EnvironmentConfigFileRef> = {};
    const nextCleared: string[] = [];

    for (const item of configPreview.items) {
      if (item.scope === "runtime_parameter") {
        if ((item.status === "reused" || item.status === "defaulted") && item.next_value != null) {
          nextParams[item.source_name] = item.next_value;
        }
      } else if (item.scope === "runtime_secret_env" || item.scope === "runtime_secret_file") {
        if (item.status === "reused" && item.next_value) {
          nextSecrets[item.source_name] = item.next_value;
        }
      } else if (item.scope === "runtime_config_file") {
        if (item.status === "reused" && item.next_value) {
          const matched = hubConfigFiles.find(f => f.file_version_id === item.next_value);
          if (matched) {
            nextFiles[item.source_name] = {
              file_version_id: matched.file_version_id,
              content_sha256: matched.content_sha256,
            };
          }
        } else if (item.status === "unmounted" && !nextCleared.includes(item.source_name)) {
          nextCleared.push(item.source_name);
        }
      }
    }

    setParamValues(nextParams);
    setSecretValues(nextSecrets);
    setConfigFileValues(nextFiles);
    setClearConfigFiles(nextCleared);
  }, [configPreview, hubConfigFiles, bindingId, releaseId, configTouched]);

  useEffect(() => {
    if (!projectId || !releaseId || !canRead) {
      setReleaseDetail(null);
      return;
    }
    let active = true;
    void hub.query<{ value: Json }>(objectPath(projectId, "releases", releaseId), () => active)
      .then(data => { if (active) setReleaseDetail(data.value ?? (data as unknown as Json)); })
      .catch(() => { if (active) setReleaseDetail(null); });
    return () => { active = false; };
  }, [projectId, releaseId, canRead]);

  if (!project) return null;

  const runtime = (releaseDetail?.runtime as Json | undefined) ?? {};
  const releaseNetworks = (runtime.networks as Record<string, ComposeNetworkSpec> | undefined) ?? {};
  const releaseServices = Object.keys((runtime.services as Record<string, Json> | undefined) ?? {});
  const paramContract = (runtime.parameter_contract as Record<string, ParamSlotSpec> | undefined) ?? {};
  const secretContract = (runtime.secret_reference_contract as Record<string, SecretSlotSpec> | undefined) ?? {};
  const configFileContract = (runtime.config_file_contract as Record<string, ConfigFileSlotSpec> | undefined) ?? {};
  const hasAnyConfigContract = Object.keys(paramContract).length > 0
    || Object.keys(secretContract).length > 0
    || Object.keys(configFileContract).length > 0;
  const releaseArtifacts = (releaseDetail?.artifacts as ReleaseArtifactMeta[] | undefined) ?? [];
  const releasePlatform = ((releaseDetail?.definition as Json | undefined)?.platform as BuildPlatform | undefined)
    ?? releaseArtifacts[0]?.platform
    ?? "linux/amd64";

  const selectedReleaseRevoked = Boolean(selectedReleaseItem?.revoked_at);
  const selectedReleaseInvalid = selectedReleaseItem?.valid === false;
  const selectedReleaseInvalidReasons = selectedReleaseItem?.invalid_reasons ?? [];

  const quotaBelowMinimum = Boolean(
    effectiveMinimum && resources && !meetsMinimumResources(resources, effectiveMinimum),
  );

  const disabledReason = hub.whyCannot("project.manage")
    ?? (!bindingId
      ? "请先绑定目标环境"
      : loadingReleases
        ? "正在读取版本列表…"
        : releasesError
          ? "读取版本列表失败，请稍后重试"
          : !releaseId
            ? "当前项目还没有可部署的版本 (Release)"
            : selectedReleaseRevoked
              ? `所选版本已撤销${selectedReleaseItem?.revoked_reason ? `（${selectedReleaseItem.revoked_reason}）` : ""}，无法部署`
              : selectedReleaseInvalid
                ? `所选版本已失效${selectedReleaseInvalidReasons.length ? `（${selectedReleaseInvalidReasons.join("、")}）` : ""}，无法部署`
                : quotaBelowMinimum
                  ? "资源配额低于当前单安装节点的固定硬上限，请调整或恢复推荐配额"
                  : undefined);

  let validatedSources: RegistryImageSourceDraftPayload[] = [];
  let sourcesError = "";
  try {
    validatedSources = normalizeRegistrySources(registryRows);
  } catch (reason) {
    sourcesError = codeOf(reason);
  }

  const finishPlanned = (planId: string | null) => {
    void hub.refresh();
    void hub.refreshInbox();
    close();
    if (planId && onPlanned) onPlanned(planId);
  };

  const saveAndAdoptConfig = async (): Promise<string | null> => {
    if (!bindingId || !releaseId || !resources) {
      setError("请先填写目标环境的资源配额");
      return null;
    }
    setError("");
    setConfigNotice("");
    setSavingConfig(true);
    const nextRevId = `cfg-${crypto.randomUUID()}`;
    const cleanParams: Record<string, string> = {};
    for (const [k, v] of Object.entries(paramValues)) {
      if (v !== "") cleanParams[k] = v;
    }
    const cleanSecrets: Record<string, string> = {};
    for (const [k, v] of Object.entries(secretValues)) {
      if (v.trim() !== "") cleanSecrets[k] = v.trim();
    }
    const cleanFiles: Record<string, EnvironmentConfigFileRef> = {};
    for (const [k, v] of Object.entries(configFileValues)) {
      if (!clearConfigFiles.includes(k) && v?.file_version_id) {
        cleanFiles[k] = v;
      }
    }
    const route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/configurations`;
    const outcome = await hub.command(route, {
      release_id: releaseId,
      expected_config_revision: configPreview?.expected_config_revision ?? environment?.config_revision ?? 0,
      configuration: {
        config_revision_id: nextRevId,
        parameters: cleanParams,
        secret_refs: cleanSecrets,
        config_files: cleanFiles,
      },
      resources,
      ...(clearConfigFiles.length > 0 ? { clear_config_files: clearConfigFiles } : {}),
    });
    setSavingConfig(false);
    if (!outcome.ok) {
      setError(outcome.error || "保存运行配置未通过");
      return null;
    }
    setAdoptedConfigRevisionId(nextRevId);
    setConfigTouched(false);
    setConfigNotice(`已保存并采用配置修订 ${nextRevId}，生成计划时将直接使用该配置。`);
    setPreviewReload(n => n + 1);
    return nextRevId;
  };

  const handlePrepare = async (e: React.FormEvent) => {
    e.preventDefault();
    if (disabledReason) return;
    if (sourcesError) {
      setError(sourcesError);
      return;
    }
    setError("");
    setMissingResult(null);
    setSubmitting(true);

    let effectiveConfigRevId = adoptedConfigRevisionId ?? configPreview?.adopted_config_revision_id ?? null;
    // 用户在建计划前主动改过运行配置，或预览提示尚有缺项且已填配额时，先保存采用再显式携带 config_revision_id 准备计划。
    if ((configTouched || (configPreview && !configPreview.compatible && hasAnyConfigContract)) && resources) {
      const savedId = await saveAndAdoptConfig();
      if (!savedId) {
        setSubmitting(false);
        return;
      }
      effectiveConfigRevId = savedId;
    }

    const route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/prepare-deployment`;
    const payload: Record<string, unknown> = { release_id: releaseId, resources };
    if (effectiveConfigRevId) {
      payload.config_revision_id = effectiveConfigRevId;
    }
    if (clearConfigFiles.length > 0 && !effectiveConfigRevId) {
      payload.clear_config_files = clearConfigFiles;
    }
    if (validatedSources.length > 0) {
      payload.registry_sources = validatedSources;
    }
    if (allowDatabaseRestart) {
      payload.allow_database_restart = true;
    }
    const outcome = await hub.command(route, payload);
    setSubmitting(false);
    if (outcome.ok && outcome.receipt) {
      const result = outcome.receipt.result as unknown as PrepareDeploymentResult;
      if (result.outcome === "planned") {
        finishPlanned(result.plan_id);
      } else if (result.outcome === "config_needed") {
        setMissingResult(result);
      } else {
        setError(result.code || "未能生成部署计划");
      }
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  const isDirty = bindingId !== initialBinding
    || !!resourceDraft
    || releaseTouched
    || configTouched
    || allowDatabaseRestart
    || registryRows.length > 0
    || Boolean(missingResult);

  return (
    <ModalShell
      title="部署指定版本"
      titleId="ch-create-plan-title"
      size="lg"
      asForm={!missingResult}
      onSubmit={missingResult ? undefined : handlePrepare}
      dirty={isDirty}
      busy={submitting}
      onClose={close}
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" onClick={requestClose} disabled={submitting}>取消</button>
          {!missingResult && (
            <ActionButton
              type="submit"
              variant="primary"
              disabled={submitting || !!disabledReason}
              disabledReason={disabledReason}
            >
              <IconRocket size={12} />
              <span>{submitting ? "正在生成并预检…" : "生成计划并预检"}</span>
            </ActionButton>
          )}
        </>
      )}
    >
      <p className="ch-field-hint" style={{ margin: 0 }}>
        选择目标环境和已打包版本，系统会自动复用兼容配置、核对节点状态并完成部署前预检。
      </p>

      <div className="ch-form-stack">
        <label className="ch-field">
          <span className="ch-field-label">目标环境</span>
          <select
            className="ch-select"
            value={bindingId}
            disabled={submitting}
            onChange={e => {
              setBindingId(e.target.value);
              setResourceDraft(null);
              setMissingResult(null);
              setError("");
            }}
            required
          >
            {environments.length === 0 && <option value="">当前项目尚未绑定环境</option>}
            {environments.map(env => {
              const detail = envDetailMap.get(env.binding_id);
              const envName = detail?.value.environment_id ?? env.environment_id ?? shortenId(env.binding_id, 14, 4);
              const targetName = detail?.value.target_id ?? env.target_id ?? "未绑定节点";
              return (
                <option key={env.binding_id} value={env.binding_id}>
                  {envName} · {targetName}
                </option>
              );
            })}
          </select>
        </label>

        <label className="ch-field">
          <span className="ch-field-label">要部署的版本 (Release)</span>
          <select
            className="ch-select"
            value={releaseId}
            disabled={loadingReleases || submitting}
            onChange={e => {
              userSelectedRelease.current = true;
              setReleaseTouched(true);
              setReleaseId(e.target.value);
              setRegistryRows([]);
              setMissingResult(null);
              setError("");
            }}
            required
          >
            {loadingReleases ? (
              <option value="">正在读取版本列表…</option>
            ) : serverReleases.length === 0 ? (
              <option value="">{releasesError ? "读取版本列表失败" : "当前项目暂无已打包版本"}</option>
            ) : (
              serverReleases.map(rel => (
                <option key={rel.object_id} value={rel.object_id}>
                  {formatReleaseOptionText(rel, nowMs)}
                </option>
              ))
            )}
          </select>
          {selectedReleaseItem?.change_summary && (
            <span className="ch-field-hint">{selectedReleaseItem.change_summary}</span>
          )}
          {(selectedReleaseRevoked || selectedReleaseInvalid) && (
            <Callout tone="danger" title={selectedReleaseRevoked ? "所选版本已撤销，不能用于部署" : "所选版本已失效，不能用于部署"}>
              {selectedReleaseItem?.revoked_reason
                || (selectedReleaseInvalidReasons.length ? selectedReleaseInvalidReasons.join("、") : "请选择其他有效版本。")}
            </Callout>
          )}
        </label>
        {releasesError && <ErrorNotice code={releasesError} prefix="读取版本列表失败" />}

        {!missingResult && (
          <DeploymentResourceFields
            value={resources}
            onChange={next => { setResourceDraft(next); setConfigTouched(true); }}
            availableCapacity={configPreview?.available_capacity ?? environment?.available_capacity ?? null}
            recommendedResources={effectiveRecommended}
            minimumResources={effectiveMinimum}
            isUsingRecommendedDefault={resolvedResources.usingRecommended}
            disabled={submitting || savingConfig}
          />
        )}

        {!missingResult && bindingId && releaseId && (
          <details
            className="ch-disclosure"
            open={configExpanded}
            onToggle={e => setConfigExpanded(e.currentTarget.open)}
          >
            <summary>
              <span style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <span>逐服务运行配置预览与调整</span>
                {previewLoading ? (
                  <span className="ch-muted" style={{ fontSize: 12 }}>正在检查…</span>
                ) : configPreview ? (
                  <StatusBadge
                    value={configPreview.compatible ? "valid" : "missing"}
                    domain="config"
                    label={configPreview.compatible ? "配置齐全（可展开修改）" : "存在缺项或待确认"}
                  />
                ) : null}
                {adoptedConfigRevisionId && (
                  <span className="ch-code-tag">将使用 <IdChip value={adoptedConfigRevisionId} /></span>
                )}
              </span>
              <IconChevronDown size={13} />
            </summary>
            <div className="ch-disclosure-body ch-form-stack">
              <DeliveryConfigFields
                hub={hub}
                projectId={project.project_id}
                environments={environments}
                envDetails={envDetails}
                releaseItems={serverReleases}
                bindingId={bindingId}
                setBindingId={setBindingId}
                releaseId={releaseId}
                setReleaseId={setReleaseId}
                envDetail={environment ?? null}
                preview={configPreview}
                previewLoading={previewLoading}
                previewError={previewError}
                paramContract={paramContract}
                secretContract={secretContract}
                configFileContract={configFileContract}
                hubSecrets={hubSecrets}
                hubConfigFiles={hubConfigFiles}
                paramValues={paramValues}
                setParamValues={next => { setParamValues(next); setConfigTouched(true); setConfigNotice(""); }}
                secretValues={secretValues}
                setSecretValues={next => { setSecretValues(next); setConfigTouched(true); setConfigNotice(""); }}
                configFileValues={configFileValues}
                setConfigFileValues={next => { setConfigFileValues(next); setConfigTouched(true); setConfigNotice(""); }}
                clearConfigFiles={clearConfigFiles}
                setClearConfigFiles={next => { setClearConfigFiles(next); setConfigTouched(true); setConfigNotice(""); }}
                resources={resources}
                setResources={next => { setResourceDraft(next); setConfigTouched(true); }}
                current={environment?.observation_status === "current"}
                refresh={() => setPreviewReload(n => n + 1)}
                onInputsCreated={() => { setPreviewReload(n => n + 1); setConfigTouched(true); }}
                hideTargetSelectors
                hideResources
              />
              {configNotice && <Callout tone="success">{configNotice}</Callout>}
              <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
                <ActionButton
                  type="button"
                  size="sm"
                  disabled={savingConfig || submitting || !hub.can("project.manage") || !resources}
                  disabledReason={hub.whyCannot("project.manage") ?? (!resources ? "请先填写环境资源配额" : undefined)}
                  onClick={() => { void saveAndAdoptConfig(); }}
                >
                  {savingConfig ? "正在保存采用…" : "仅保存并采用配置"}
                </ActionButton>
              </div>
            </div>
          </details>
        )}

        <ReleaseNetworksSummary networks={releaseNetworks} />

        <label className="ch-check">
          <input
            type="checkbox"
            checked={allowDatabaseRestart}
            disabled={submitting}
            onChange={e => { setAllowDatabaseRestart(e.target.checked); setMissingResult(null); }}
          />
          <span>允许数据库凭据轮换与重启数据库服务（维护窗口内短暂中断数据库）</span>
        </label>

        <RegistrySourcesEditor
          services={releaseServices}
          artifacts={releaseArtifacts}
          defaultPlatform={releasePlatform}
          credentials={registryCredentials}
          rows={registryRows}
          setRows={next => { setRegistryRows(next); setMissingResult(null); }}
          disabled={submitting}
        />
      </div>

      {missingResult && (
        <div className="ch-card-subtle">
          <Callout tone="warn" title="请补充部署配置">
            {missingResult.missing_resources ? "请填写环境资源配额，并补齐下方缺项。" : "请补齐下方缺项，原有兼容配置会自动沿用。"}
          </Callout>
          <MissingConfigForm
            hub={hub}
            projectId={project.project_id}
            bindingId={bindingId}
            releaseId={releaseId}
            missingParameters={missingResult.missing_parameters}
            missingSecretSlots={missingResult.missing_secret_slots}
            missingConfigFiles={missingResult.missing_config_files}
            initialResources={resources}
            onResourcesChange={setResourceDraft}
            availableCapacity={missingResult.available_capacity}
            recommendedResources={effectiveRecommended}
            minimumResources={effectiveMinimum}
            registrySources={validatedSources}
            allowDatabaseRestart={allowDatabaseRestart}
            disabledReason={hub.whyCannot("project.manage")}
            submitLabel="补充并生成计划"
            onPrepared={result => {
              if (result.outcome === "planned") {
                finishPlanned(result.plan_id);
              } else if (result.outcome === "config_needed") {
                setMissingResult(result);
              }
            }}
          />
        </div>
      )}

      {error && <ErrorNotice code={error} prefix="生成部署计划失败" />}
    </ModalShell>
  );
}
