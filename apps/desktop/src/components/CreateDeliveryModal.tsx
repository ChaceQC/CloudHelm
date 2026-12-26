import { useEffect, useMemo, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import "../styles/deploy.css";
import type {
  DeliverySummaryItem, EnvironmentConfigFileListView, EnvironmentConfigFileRef,
  EnvironmentConfigFileView, EnvironmentConfigPreview, EnvironmentListView,
  EnvironmentSecretListView, EnvironmentSecretView, EnvironmentView, Json,
  ReleaseListItem, ReleaseListView, ResourceVector, TargetListItemView, TargetListView,
} from "../types";
import type { Hub } from "../useHub";
import {
  type ConfigFileSlotSpec, DeliveryConfigFields, type ParamSlotSpec, type SecretSlotSpec,
} from "./DeliveryConfigFields";
import { ModalShell } from "./ModalShell";
import type { ReleaseDraft } from "./ProductCheck";
import { ActionButton, Callout, ErrorNotice } from "./Primitives";
import { ReleasePreparation } from "./ReleasePreparation";

export type DeliveryCreateKind = "release" | "environment" | "configuration";

const ENV_NAME_SUGGESTIONS = ["prod", "staging", "dev", "test"] as const;

function formatTrimmed(value: number, digits = 2): string {
  return value.toFixed(digits).replace(/\.?0+$/, "");
}

function formatCapacityUnits(cap: ResourceVector): string {
  const cores = formatTrimmed(cap.cpu_millicores / 1000, 2);
  const memGib = formatTrimmed(cap.memory_mib / 1024, 2);
  const diskGib = formatTrimmed(cap.disk_bytes / (1024 * 1024 * 1024), 2);
  return `${cores} 核 / ${memGib} GiB 内存 / ${diskGib} GiB 磁盘`;
}

function heartbeatLabel(status: TargetListItemView["heartbeat_status"]): string {
  if (status === "online") return "在线";
  if (status === "stale") return "心跳过期";
  return "未上报心跳";
}

export function CreateDeliveryModal({
  hub,
  objects,
  initialKind = "release",
  initialBindingId,
  initialReleaseId,
  initialDeliveryId = null,
  initialTarget,
  close,
}: {
  hub: Hub;
  objects: DeliverySummaryItem[];
  initialKind?: DeliveryCreateKind;
  initialBindingId?: string;
  initialReleaseId?: string;
  initialDeliveryId?: string | null;
  initialTarget?: { targetId: string; installationId: string };
  close: () => void;
}) {
  const project = hub.snapshot?.project;
  const releases = useMemo(() => objects.filter(o => o.kind === "release"), [objects]);
  const environments = useMemo(() => objects.filter(o => o.kind === "environment"), [objects]);
  const focusedBindEnv = initialKind === "environment";

  const [kind, setKind] = useState<DeliveryCreateKind>(initialKind);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [adoptedNotice, setAdoptedNotice] = useState("");

  const [draft, setDraft] = useState<ReleaseDraft | null>(null);

  const [envId, setEnvId] = useState("");
  const [targetId, setTargetId] = useState(initialTarget?.targetId ?? "");
  const [installId, setInstallId] = useState(initialTarget?.installationId ?? "");
  const [registeredTargets, setRegisteredTargets] = useState<TargetListItemView[]>([]);
  const [envDetailsList, setEnvDetailsList] = useState<EnvironmentView[]>([]);
  const [releaseItems, setReleaseItems] = useState<ReleaseListItem[]>([]);

  const [bindingId, setBindingId] = useState(initialBindingId || environments[0]?.object_id || "");
  const [releaseId, setReleaseId] = useState(initialReleaseId || (releases.length === 1 ? releases[0].object_id : ""));
  const [expectedCfgRev, setExpectedCfgRev] = useState(0);
  const [configRevId] = useState(() => `cfg-${crypto.randomUUID()}`);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [secretValues, setSecretValues] = useState<Record<string, string>>({});
  const [configFileValues, setConfigFileValues] = useState<Record<string, EnvironmentConfigFileRef>>({});
  const [clearConfigFiles, setClearConfigFiles] = useState<string[]>([]);
  const [resourceDraft, setResourceDraft] = useState<ResourceVector | null>(null);
  const [reload, setReload] = useState(0);

  const [envDetail, setEnvDetail] = useState<EnvironmentView | null>(null);
  const [relDetail, setRelDetail] = useState<Json | null>(null);
  const [configPreview, setConfigPreview] = useState<EnvironmentConfigPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [hubSecrets, setHubSecrets] = useState<EnvironmentSecretView[]>([]);
  const [hubConfigFiles, setHubConfigFiles] = useState<EnvironmentConfigFileView[]>([]);
  const [envTouched, setEnvTouched] = useState(false);
  const [configTouched, setConfigTouched] = useState(false);

  useEffect(() => {
    if (kind === "release" || !project) return;
    let active = true;
    const projectBase = `/api/projects/${encodeURIComponent(project.project_id)}`;
    void hub.query<TargetListView>(`${projectBase}/targets`).then(data => {
      if (!active) return;
      setRegisteredTargets(data.items);
      if (!targetId && !installId && data.items.length > 0) {
        const preferred = data.items.find(t => t.heartbeat_status === "online") ?? data.items[0];
        setTargetId(preferred.target_id);
        setInstallId(preferred.installation_id);
      }
    }).catch(() => { if (active) setRegisteredTargets([]); });

    if (kind === "configuration") {
      void hub.query<EnvironmentListView>(`${projectBase}/environments`).then(data => {
        if (active) setEnvDetailsList(data.items);
      }).catch(() => { if (active) setEnvDetailsList([]); });
      void hub.query<ReleaseListView>(`${projectBase}/releases`).then(data => {
        if (!active) return;
        setReleaseItems(data.items);
        if (!releaseId) {
          const preferred = data.items.find(rel => rel.valid !== false && !rel.revoked_at) ?? data.items[0];
          if (preferred && data.items.length === 1) {
            setReleaseId(preferred.object_id);
          }
        }
      }).catch(() => { if (active) setReleaseItems([]); });
    }
    return () => { active = false; };
  }, [kind, project?.project_id, reload]);

  useEffect(() => {
    if (kind !== "configuration" || !project || !bindingId) {
      setEnvDetail(null);
      setHubSecrets([]);
      setHubConfigFiles([]);
      return;
    }
    let active = true;
    const base = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}`;
    void hub.query<EnvironmentView>(base).then(data => {
      if (!active) return;
      setEnvDetail(data);
      if (data.config_revision != null) setExpectedCfgRev(Number(data.config_revision));
    }).catch(() => { if (active) setEnvDetail(null); });
    void hub.query<EnvironmentSecretListView>(`${base}/secrets`).then(data => {
      if (active) setHubSecrets(data.items);
    }).catch(() => { if (active) setHubSecrets([]); });
    void hub.query<EnvironmentConfigFileListView>(`${base}/config-files`).then(data => {
      if (active) setHubConfigFiles(data.items);
    }).catch(() => { if (active) setHubConfigFiles([]); });
    return () => { active = false; };
  }, [kind, project?.project_id, bindingId, reload]);

  // 切换环境或版本时清空当前编辑值，避免不同环境或版本间串用选项。
  useEffect(() => {
    setParamValues({});
    setSecretValues({});
    setConfigFileValues({});
    setClearConfigFiles([]);
    setConfigTouched(false);
    setConfigPreview(null);
    setPreviewError("");
    setAdoptedNotice("");
  }, [bindingId, releaseId]);

  useEffect(() => {
    if (kind !== "configuration" || !project || !releaseId) { setRelDetail(null); return; }
    let active = true;
    setRelDetail(null);
    void hub.query<Json>(objectPath(project.project_id, "releases", releaseId)).then(data => {
      if (!active) return;
      setRelDetail(data);
    }).catch(() => { if (active) setRelDetail(null); });
    return () => { active = false; };
  }, [kind, project?.project_id, releaseId]);

  // 请求只读配置预览接口，按服务端给出的线上复用与声明默认值初始化，不从验证配置借值、也不按名字自动顶替密钥。
  useEffect(() => {
    if (kind !== "configuration" || !project || !bindingId || !releaseId) {
      setConfigPreview(null);
      setPreviewLoading(false);
      setPreviewError("");
      return;
    }
    let active = true;
    setPreviewLoading(true);
    setPreviewError("");
    const query = new URLSearchParams({ release_id: releaseId });
    if (initialDeliveryId) query.set("delivery_id", initialDeliveryId);
    const route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/config-preview?${query.toString()}`;
    void hub.query<EnvironmentConfigPreview>(route, () => active)
      .then(data => {
        if (!active) return;
        setConfigPreview(data);
        setExpectedCfgRev(data.expected_config_revision);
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
  }, [kind, project?.project_id, bindingId, releaseId, initialDeliveryId, reload]);

  // 仅根据只读配置预览中明确复用或默认的值初始化表单，用户修改后不再覆盖。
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

  const relRuntime = ((relDetail?.value as Json | undefined)?.runtime as Json | undefined) ?? {};
  const paramContract = (relRuntime.parameter_contract as Record<string, ParamSlotSpec> | undefined) ?? {};
  const secretContract = (relRuntime.secret_reference_contract as Record<string, SecretSlotSpec> | undefined) ?? {};
  const configFileContract = (relRuntime.config_file_contract as Record<string, ConfigFileSlotSpec> | undefined) ?? {};

  const environment = envDetail?.object_id === bindingId ? envDetail : null;
  const binding = environment?.value;
  const observation = environment?.observation;
  const configTarget = registeredTargets.find(t => t.target_id === binding?.target_id && t.installation_id === binding?.installation_id);
  const current = !!configTarget && observation?.executor_instance === configTarget.executor_instance
    && observation?.generation === configTarget.generation && environment?.observation_status === "current";
  const resources = resourceDraft ?? configPreview?.resources ?? environment?.resources ?? null;

  const selectedReleaseItem = useMemo(
    () => releaseItems.find(rel => rel.object_id === releaseId) ?? null,
    [releaseItems, releaseId],
  );
  const selectedReleaseInvalid = Boolean(selectedReleaseItem && (selectedReleaseItem.valid === false || selectedReleaseItem.revoked_at));

  const pickedBindTarget = useMemo(
    () => registeredTargets.find(t => t.target_id === targetId && (!installId || t.installation_id === installId))
      ?? registeredTargets.find(t => t.target_id === targetId)
      ?? null,
    [registeredTargets, targetId, installId],
  );

  if (!project) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setAdoptedNotice("");
    let route = "";
    let body: Record<string, unknown> = {};
    try {
      if (kind === "release") {
        if (!draft) throw new Error("请先完成发布验证");
        route = `/api/projects/${encodeURIComponent(project.project_id)}/releases`;
        body = {
          validation_operation_id: draft.validation_operation_id,
          ...(draft.delivery_id ? { delivery_id: draft.delivery_id } : {}),
        };
      } else if (kind === "environment") {
        if (!envId.trim()) throw new Error("请填写环境名称");
        if (!targetId.trim() || !installId.trim()) throw new Error("请先选择已接入的服务器节点");
        route = `/api/projects/${encodeURIComponent(project.project_id)}/environments`;
        body = {
          environment_id: envId.trim(),
          target_id: targetId.trim(),
          installation_id: installId.trim(),
        };
      } else {
        if (!bindingId || !releaseId) throw new Error("请先选择目标环境与版本");
        if (selectedReleaseInvalid) throw new Error("所选版本已失效或撤销，不能用于配置和部署");
        if (!resources) throw new Error("请填写目标环境的资源配额");
        route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/configurations`;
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
        body = {
          release_id: releaseId,
          expected_config_revision: expectedCfgRev,
          configuration: {
            config_revision_id: configRevId,
            parameters: cleanParams,
            secret_refs: cleanSecrets,
            config_files: cleanFiles,
          },
          resources,
          ...(initialDeliveryId ? { delivery_id: initialDeliveryId } : {}),
          ...(clearConfigFiles.length > 0 ? { clear_config_files: clearConfigFiles } : {}),
        };
      }
    } catch (reason) {
      setError(codeOf(reason));
      return;
    }

    setSubmitting(true);
    const outcome = await hub.command(route, body);
    setSubmitting(false);
    if (outcome.ok) {
      void hub.refresh();
      void hub.refreshInbox();
      if (kind === "configuration" && initialDeliveryId) {
        setAdoptedNotice("已保存并采用配置，后端将自动按原交付和原 Release 续跑。");
      }
      close();
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  const disabledReason = hub.whyCannot("project.manage")
    ?? (kind === "release" && !draft ? "请先完成发布验证" : undefined)
    ?? (kind === "environment" && (!targetId || !installId) ? "请先选择已接入的服务器节点" : undefined)
    ?? (kind === "environment" && !envId.trim() ? "请填写环境名称（如 prod 或 staging）" : undefined)
    ?? (kind === "configuration" && (!bindingId || !releaseId) ? "请先选择目标环境与版本" : undefined)
    ?? (kind === "configuration" && selectedReleaseInvalid ? "所选版本已失效或撤销，请改选有效版本" : undefined)
    ?? (kind === "configuration" && !relDetail ? "正在读取所选版本的配置要求…" : undefined)
    ?? (kind === "configuration" && !resources ? "请填写环境资源配额" : undefined);

  const isDirty = kind === "release"
    ? Boolean(draft)
    : kind === "environment"
      ? (envId.trim() !== "" || envTouched)
      : configTouched;

  return (
    <ModalShell
      title={kind === "environment" ? "绑定新环境" : kind === "release" ? "手动创建 Release" : "编辑环境运行配置"}
      titleId="ch-delivery-create-title"
      size="lg"
      asForm
      onSubmit={handleSubmit}
      dirty={isDirty}
      busy={submitting}
      onClose={close}
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" onClick={requestClose} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !hub.can("project.manage") || !!disabledReason}
            disabledReason={disabledReason}
          >
            {submitting
              ? "正在提交…"
              : kind === "release"
                ? "创建 Release"
                : kind === "environment"
                  ? "绑定环境"
                  : "保存并采用配置"}
          </ActionButton>
        </>
      )}
    >
      <p className="ch-field-hint" style={{ margin: 0 }}>
        {kind === "environment"
          ? `项目：${project.name} · 选择已接入的服务器节点并指定环境名（如 staging / prod）`
          : `项目：${project.name} · 为所选环境和版本设置运行参数、资源配额与密钥引用`}
      </p>

      {!focusedBindEnv && (
        <div className="ch-preset-row">
          {([
            ["environment", "绑定新环境"],
            ["release", "手动打包 Release"],
            ["configuration", "创建配置修订"],
          ] as const).map(([k, label]) => (
            <button
              key={k}
              type="button"
              className={`ch-preset-btn ${kind === k ? "active" : ""}`}
              onClick={() => { if (kind !== k) setDraft(null); setKind(k); setError(""); }}
            >
              {label}
            </button>
          ))}
        </div>
      )}

      {kind === "release" && <ReleasePreparation hub={hub} setDraft={setDraft} />}

      {kind === "environment" && (
        <div className="ch-form-stack">
          <label className="ch-field">
            <span className="ch-field-label">目标服务器节点</span>
            {registeredTargets.length > 0 ? (
              <select
                className="ch-select"
                value={targetId}
                required
                onChange={e => {
                  const picked = registeredTargets.find(t => t.target_id === e.target.value);
                  if (picked) {
                    setTargetId(picked.target_id);
                    setInstallId(picked.installation_id);
                    setEnvTouched(true);
                  } else {
                    setTargetId("");
                    setInstallId("");
                  }
                }}
              >
                <option value="">请选择服务器节点</option>
                {registeredTargets.map(t => (
                  <option key={`${t.target_id}-${t.installation_id}`} value={t.target_id}>
                    {t.target_id}{t.display_host ? ` (${t.display_host})` : ""} · {t.platform} · {heartbeatLabel(t.heartbeat_status)} · 已绑 {t.binding_count} 个环境
                  </option>
                ))}
              </select>
            ) : (
              <Callout tone="warn" title="还没有已接入的服务器节点">
                请先在「发布与环境 → 服务器节点」点击「接入新节点」完成 Remote Agent 安装，再回来绑定环境。
              </Callout>
            )}
            {pickedBindTarget && (
              <span className="ch-field-hint">
                节点总容量：{formatCapacityUnits(pickedBindTarget.capacity)}
                {pickedBindTarget.available_capacity
                  ? ` · 剩余可用：${formatCapacityUnits(pickedBindTarget.available_capacity)}`
                  : ""}
              </span>
            )}
          </label>

          {pickedBindTarget && pickedBindTarget.heartbeat_status === "never_observed" && (
            <Callout tone="warn" title="所选节点尚未上报心跳">
              节点「{pickedBindTarget.target_id}」刚完成接入，还没有收到首次心跳。现在可以先完成环境绑定，但需等节点上线后才能预检和部署。
            </Callout>
          )}
          {pickedBindTarget && pickedBindTarget.heartbeat_status === "stale" && (
            <Callout tone="warn" title="所选节点心跳过期，可能已离线">
              节点「{pickedBindTarget.target_id}」最近一次心跳已过期，请核对目标机 Remote Agent 服务和网络连接。
            </Callout>
          )}

          <div className="ch-field">
            <span className="ch-field-label">环境名称</span>
            <input
              className="ch-input ch-input-mono"
              value={envId}
              onChange={e => setEnvId(e.target.value)}
              required
              maxLength={160}
              placeholder="例如 prod / staging / test"
            />
            <div className="ch-slot-chips">
              <span className="ch-muted" style={{ fontSize: 12 }}>常用名称：</span>
              {ENV_NAME_SUGGESTIONS.map(name => (
                <button
                  key={name}
                  type="button"
                  className={`ch-slot-chip ${envId.trim() === name ? "active" : ""}`}
                  onClick={() => setEnvId(name)}
                >
                  {name}
                </button>
              ))}
            </div>
            <span className="ch-field-hint">
              绑定后会在发布列表以「{envId.trim() || "环境名"} · {targetId || "节点名"}」展示，同一环境名创建后不可改绑其他节点。
            </span>
          </div>
        </div>
      )}

      {kind === "configuration" && (
        <DeliveryConfigFields
          hub={hub}
          projectId={project.project_id}
          environments={environments}
          envDetails={envDetailsList}
          releases={releases}
          releaseItems={releaseItems}
          selectedTarget={configTarget ?? null}
          bindingId={bindingId}
          setBindingId={v => { setBindingId(v); setResourceDraft(null); }}
          releaseId={releaseId}
          setReleaseId={v => { setReleaseId(v); }}
          envDetail={environment}
          preview={configPreview}
          previewLoading={previewLoading}
          previewError={previewError}
          paramContract={paramContract}
          secretContract={secretContract}
          configFileContract={configFileContract}
          hubSecrets={hubSecrets}
          hubConfigFiles={hubConfigFiles}
          paramValues={paramValues}
          setParamValues={next => { setParamValues(next); setConfigTouched(true); }}
          secretValues={secretValues}
          setSecretValues={next => { setSecretValues(next); setConfigTouched(true); }}
          configFileValues={configFileValues}
          setConfigFileValues={next => { setConfigFileValues(next); setConfigTouched(true); }}
          clearConfigFiles={clearConfigFiles}
          setClearConfigFiles={next => { setClearConfigFiles(next); setConfigTouched(true); }}
          resources={resources}
          setResources={next => { setResourceDraft(next); setConfigTouched(true); }}
          current={current}
          refresh={() => setReload(n => n + 1)}
          onInputsCreated={() => { setReload(n => n + 1); setConfigTouched(true); }}
        />
      )}

      {adoptedNotice && <Callout tone="success">{adoptedNotice}</Callout>}
      {error && <ErrorNotice code={error} prefix="提交未完成" />}
    </ModalShell>
  );
}
