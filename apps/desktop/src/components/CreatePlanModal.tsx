import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import { formatRelativeTime, shortenId } from "../lib/format";
import { useHubTime } from "../lib/hubTime";
import type {
  BuildPlatform, ComposeNetworkSpec, DeliverySummaryItem, EnvironmentListView, EnvironmentView,
  Json, PrepareDeploymentResult, RegistryCredentialListView, RegistryCredentialView,
  RegistryImageSource, ReleaseListItem, ReleaseListView, ResourceVector, Task,
} from "../types";
import type { Hub } from "../useHub";
import { DeploymentResourceFields } from "./DeploymentResourceFields";
import { IconChevronDown, IconPlus, IconRocket } from "./Icons";
import { MissingConfigForm } from "./MissingConfigForm";
import { ModalShell } from "./ModalShell";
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

function formatReleaseOptionText(
  rel: ReleaseListItem,
  taskTitleMap: Map<string, string>,
  nowMs: number,
): string {
  const seq = rel.sequence_number != null ? `#${rel.sequence_number}` : "";
  const taskId = typeof rel.value.task_id === "string" ? rel.value.task_id : "";
  const shortCommit = typeof rel.value.source_commit === "string" ? rel.value.source_commit.slice(0, 8) : "";
  const srcRev = rel.source_revision_id ?? (typeof rel.value.source_revision_id === "string" ? rel.value.source_revision_id : "");
  const fallback = !taskId
    ? `源码提交 ${shortCommit || (srcRev ? shortenId(srcRev, 10) : shortenId(rel.object_id, 12, 6))}`
    : shortenId(rel.object_id, 12, 6);
  const title = rel.task_title || (taskId ? taskTitleMap.get(taskId) : undefined) || fallback;
  const relTime = rel.created_at ? formatRelativeTime(rel.created_at, nowMs)?.text : "";
  const statusTag = rel.revoked_at ? "[已撤销] " : rel.valid === false ? "[已失效] " : "";
  const parts = [`${statusTag}${seq ? `${seq} ${title}` : title}`];
  if (shortCommit) parts.push(shortCommit);
  if (relTime) parts.push(relTime);
  return parts.join(" · ");
}

export function CreatePlanModal({
  hub,
  objects,
  initialBindingId,
  initialReleaseId,
  onPlanned,
  close,
}: {
  hub: Hub;
  objects: DeliverySummaryItem[];
  initialBindingId?: string;
  initialReleaseId?: string;
  onPlanned?: (planId: string) => void;
  close: () => void;
}) {
  const project = hub.snapshot?.project;
  const projectId = project?.project_id ?? "";
  const canRead = !!hub.snapshot?.available_actions.includes("resource.read");
  const environments = useMemo(() => objects.filter(o => o.kind === "environment"), [objects]);
  const taskTitleMap = useMemo(
    () => new Map<string, string>((hub.tasks ?? []).map((t: Task) => [t.task_id, t.declaration.title])),
    [hub.tasks],
  );
  const nowMs = useHubTime(60_000);

  const [serverReleases, setServerReleases] = useState<ReleaseListItem[]>([]);
  const [envDetails, setEnvDetails] = useState<EnvironmentView[]>([]);
  const [loadingReleases, setLoadingReleases] = useState(false);
  const [releasesError, setReleasesError] = useState("");
  const [releaseDetail, setReleaseDetail] = useState<Json | null>(null);
  const [registryCredentials, setRegistryCredentials] = useState<RegistryCredentialView[]>([]);
  const initialBinding = initialBindingId || environments[0]?.object_id || "";
  const [bindingId, setBindingId] = useState(initialBinding);
  const [resourceDraft, setResourceDraft] = useState<ResourceVector | null>(null);
  const [releaseId, setReleaseId] = useState(initialReleaseId ?? "");
  const [releaseTouched, setReleaseTouched] = useState(false);
  const [allowDatabaseRestart, setAllowDatabaseRestart] = useState(false);
  const [registryRows, setRegistryRows] = useState<RegistrySourceDraft[]>([]);
  const userSelectedRelease = useRef(Boolean(initialReleaseId));
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [missingResult, setMissingResult] = useState<PrepareDeploymentResult | null>(null);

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
    void hub.query<ReleaseListView>(`${projectBase}/releases`, () => active)
      .then(data => {
        if (!active) return;
        setServerReleases(data.items);
        if (!userSelectedRelease.current) {
          const preferred = data.items.find(rel => rel.valid !== false && !rel.revoked_at) ?? data.items[0];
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
  const resources = resourceDraft ?? missingResult?.resources ?? environment?.resources ?? null;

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

  if (!project) return null;

  const runtime = (releaseDetail?.runtime as Json | undefined) ?? {};
  const releaseNetworks = (runtime.networks as Record<string, ComposeNetworkSpec> | undefined) ?? {};
  const releaseServices = Object.keys((runtime.services as Record<string, Json> | undefined) ?? {});
  const releaseArtifacts = (releaseDetail?.artifacts as ReleaseArtifactMeta[] | undefined) ?? [];
  const releasePlatform = ((releaseDetail?.definition as Json | undefined)?.platform as BuildPlatform | undefined)
    ?? releaseArtifacts[0]?.platform
    ?? "linux/amd64";

  const selectedReleaseRevoked = Boolean(selectedReleaseItem?.revoked_at);
  const selectedReleaseInvalid = selectedReleaseItem?.valid === false;
  const selectedReleaseInvalidReasons = selectedReleaseItem?.invalid_reasons ?? [];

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
                : undefined);

  let validatedSources: RegistryImageSource[] = [];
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
    const payload: Record<string, unknown> = { release_id: releaseId, resources };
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
              const detail = envDetailMap.get(env.object_id);
              const envName = detail?.value.environment_id ?? env.environment_id ?? shortenId(env.object_id, 14, 4);
              const targetName = detail?.value.target_id ?? env.target_id ?? "未绑定节点";
              return (
                <option key={env.object_id} value={env.object_id}>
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
                  {formatReleaseOptionText(rel, taskTitleMap, nowMs)}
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
            onChange={setResourceDraft}
            availableCapacity={environment?.available_capacity ?? null}
            disabled={submitting}
          />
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
