import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import { shortenId } from "../lib/format";
import type {
  BuildPlatform, ComposeNetworkSpec, DeliverySummaryItem, Json, PrepareDeploymentResult,
  RegistryCredentialListView, RegistryCredentialView, RegistryImageSource, ReleaseListItem, ReleaseListView,
} from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown, IconClose, IconPlus, IconRocket } from "./Icons";
import { MissingConfigForm } from "./MissingConfigForm";
import { ActionButton, Callout, ErrorNotice, StatusBadge } from "./Primitives";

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

export function normalizeRegistrySources(rows: RegistrySourceDraft[]): RegistryImageSource[] {
  const seen = new Set<string>();
  const result: RegistryImageSource[] = [];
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

export function CreatePlanModal({
  hub,
  objects,
  initialBindingId,
  onPlanned,
  close,
}: {
  hub: Hub;
  objects: DeliverySummaryItem[];
  initialBindingId?: string;
  onPlanned?: (planId: string) => void;
  close: () => void;
}) {
  const project = hub.snapshot?.project;
  const projectId = project?.project_id ?? "";
  const canRead = !!hub.snapshot?.available_actions.includes("resource.read");
  const environments = useMemo(() => objects.filter(o => o.kind === "environment"), [objects]);

  const [serverReleases, setServerReleases] = useState<ReleaseListItem[]>([]);
  const [loadingReleases, setLoadingReleases] = useState(false);
  const [releasesError, setReleasesError] = useState("");
  const [releaseDetail, setReleaseDetail] = useState<Json | null>(null);
  const [registryCredentials, setRegistryCredentials] = useState<RegistryCredentialView[]>([]);
  const [bindingId, setBindingId] = useState(initialBindingId || environments[0]?.object_id || "");
  const [releaseId, setReleaseId] = useState("");
  const [allowDatabaseRestart, setAllowDatabaseRestart] = useState(false);
  const [registryRows, setRegistryRows] = useState<RegistrySourceDraft[]>([]);
  const userSelectedRelease = useRef(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [missingResult, setMissingResult] = useState<PrepareDeploymentResult | null>(null);

  useEffect(() => {
    if (!projectId || !hub.generation || !canRead) {
      setServerReleases([]);
      setRegistryCredentials([]);
      setLoadingReleases(false);
      setReleasesError("");
      return;
    }
    let active = true;
    setLoadingReleases(true);
    setReleasesError("");
    void hub.query<ReleaseListView>(`/api/projects/${encodeURIComponent(projectId)}/releases`, () => active)
      .then(data => {
        if (!active) return;
        setServerReleases(data.items);
        if (!userSelectedRelease.current) {
          setReleaseId(data.items[0]?.object_id ?? "");
        }
      })
      .catch(reason => {
        if (!active || sessionChanged(reason)) return;
        setReleasesError(codeOf(reason));
      })
      .finally(() => {
        if (active) setLoadingReleases(false);
      });
    void hub.query<RegistryCredentialListView>(
      `/api/projects/${encodeURIComponent(projectId)}/registry-credentials`,
      () => active,
    )
      .then(data => { if (active) setRegistryCredentials(data.items); })
      .catch(() => { if (active) setRegistryCredentials([]); });
    return () => { active = false; };
  }, [projectId, hub.generation, canRead]);

  const selectedReleaseItem = useMemo(
    () => serverReleases.find(rel => rel.object_id === releaseId) ?? null,
    [serverReleases, releaseId],
  );

  useEffect(() => {
    if (!projectId || !releaseId || !canRead) {
      setReleaseDetail(null);
      return;
    }
    if (selectedReleaseItem && (selectedReleaseItem.value as Json).runtime) {
      setReleaseDetail(selectedReleaseItem.value as Json);
      return;
    }
    let active = true;
    void hub.query<{ value: Json }>(objectPath(projectId, "releases", releaseId), () => active)
      .then(data => { if (active) setReleaseDetail(data.value ?? (data as unknown as Json)); })
      .catch(() => { if (active) setReleaseDetail(null); });
    return () => { active = false; };
  }, [projectId, releaseId, canRead, selectedReleaseItem]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  if (!project) return null;

  const runtime = (releaseDetail?.runtime as Json | undefined) ?? {};
  const releaseNetworks = (runtime.networks as Record<string, ComposeNetworkSpec> | undefined) ?? {};
  const releaseServices = Object.keys((runtime.services as Record<string, Json> | undefined) ?? {});
  const releaseArtifacts = (releaseDetail?.artifacts as ReleaseArtifactMeta[] | undefined) ?? [];
  const releasePlatform = ((releaseDetail?.definition as Json | undefined)?.platform as BuildPlatform | undefined)
    ?? releaseArtifacts[0]?.platform
    ?? "linux/amd64";

  const disabledReason = hub.whyCannot("project.manage")
    ?? (!bindingId
      ? "请先绑定目标环境"
      : loadingReleases
        ? "正在读取版本列表…"
        : releasesError
          ? "读取版本列表失败，请稍后重试"
          : !releaseId
            ? "当前项目还没有可部署的版本 (Release)"
            : undefined);

  let validatedSources: RegistryImageSource[] = [];
  let sourcesError = "";
  try {
    validatedSources = normalizeRegistrySources(registryRows);
  } catch (reason) {
    sourcesError = codeOf(reason);
  }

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
    const route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/prepare-deployment`;
    const payload: Record<string, unknown> = { release_id: releaseId };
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
        void hub.refreshInbox();
        close();
        if (result.plan_id && onPlanned) onPlanned(result.plan_id);
      } else if (result.outcome === "config_needed") {
        setMissingResult(result);
      } else {
        setError(result.code || "未能生成部署计划");
      }
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-create-plan-title"
      onClick={e => { if (e.target === e.currentTarget && !submitting) close(); }}
    >
      <div className="ch-modal" style={{ width: "min(640px, 100%)" }}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-create-plan-title" className="ch-modal-title">部署指定版本</h2>
            <span className="ch-field-hint">
              选择目标环境和 Release，后台会自动复用兼容配置、获取最新节点状态并提前跑完部署前预检
            </span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <form id="ch-prepare-deploy-form" className="ch-form-stack" onSubmit={handlePrepare}>
            <label className="ch-field">
              <span className="ch-field-label">目标环境</span>
              <select
                className="ch-select"
                value={bindingId}
                onChange={e => { setBindingId(e.target.value); setMissingResult(null); setError(""); }}
                required
              >
                {environments.length === 0 && <option value="">当前项目尚未绑定环境</option>}
                {environments.map(env => (
                  <option key={env.object_id} value={env.object_id}>
                    {env.target_id ?? shortenId(env.object_id)} ({shortenId(env.object_id, 10, 4)})
                  </option>
                ))}
              </select>
            </label>

            <label className="ch-field">
              <span className="ch-field-label">要部署的版本 (Release)</span>
              <select
                className="ch-select ch-input-mono"
                value={releaseId}
                disabled={loadingReleases}
                onChange={e => {
                  userSelectedRelease.current = true;
                  setReleaseId(e.target.value);
                  setRegistryRows([]);
                  setMissingResult(null);
                  setError("");
                }}
                required
              >
                {loadingReleases ? (
                  <option value="">正在读取 Release 列表…</option>
                ) : serverReleases.length === 0 ? (
                  <option value="">{releasesError ? "读取 Release 列表失败" : "当前项目暂无 Release"}</option>
                ) : (
                  serverReleases.map(rel => (
                    <option key={rel.object_id} value={rel.object_id}>
                      {shortenId(rel.object_id, 18, 6)}
                      {typeof rel.value.source_commit === "string" ? ` · ${rel.value.source_commit.slice(0, 8)}` : ""}
                      {typeof rel.value.task_id === "string" ? ` · 任务 ${shortenId(rel.value.task_id, 10, 4)}` : ""}
                    </option>
                  ))
                )}
              </select>
            </label>
            {releasesError && <ErrorNotice code={releasesError} prefix="读取版本列表失败" />}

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
          </form>

          {missingResult && (
            <div className="ch-card-subtle">
              <Callout tone="warn" title="该版本新增了必需配置项">
                请补充下方新增参数、密钥引用或配置文件，原有兼容配置会自动沿用。
              </Callout>
              <MissingConfigForm
                hub={hub}
                projectId={project.project_id}
                bindingId={bindingId}
                releaseId={releaseId}
                missingParameters={missingResult.missing_parameters}
                missingSecretSlots={missingResult.missing_secret_slots}
                missingConfigFiles={missingResult.missing_config_files}
                registrySources={validatedSources}
                allowDatabaseRestart={allowDatabaseRestart}
                disabledReason={hub.whyCannot("project.manage")}
                submitLabel="补充并生成计划"
                onPrepared={result => {
                  if (result.outcome === "planned") {
                    close();
                    if (result.plan_id && onPlanned) onPlanned(result.plan_id);
                  } else if (result.outcome === "config_needed") {
                    setMissingResult(result);
                  }
                }}
              />
            </div>
          )}

          {error && <ErrorNotice code={error} prefix="生成部署计划失败" />}
        </div>

        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          {!missingResult && (
            <ActionButton
              type="submit"
              form="ch-prepare-deploy-form"
              variant="primary"
              disabled={submitting || !!disabledReason}
              disabledReason={disabledReason}
            >
              <IconRocket size={12} />
              <span>{submitting ? "正在生成并预检…" : "生成计划并预检"}</span>
            </ActionButton>
          )}
        </div>
      </div>
    </div>
  );
}
