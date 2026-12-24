import { useEffect, useMemo, useState } from "react";
import { codeOf, objectPath } from "../api";
import { formatBytes, shortenId } from "../lib/format";
import type {
  DeliverySummaryItem, EnvironmentConfigFileListView, EnvironmentConfigFileRef,
  EnvironmentConfigFileView, EnvironmentSecretListView, EnvironmentSecretView,
  Json, ResourceVector, TargetListItemView, TargetListView,
} from "../types";
import type { Hub } from "../useHub";
import {
  type ConfigFileSlotSpec, DeliveryConfigFields, type ParamSlotSpec, type SecretSlotSpec,
} from "./DeliveryConfigFields";
import { ReleasePreparation } from "./ReleasePreparation";
import type { ReleaseDraft } from "./ProductCheck";
import { IconClose } from "./Icons";
import { ActionButton, Callout, ErrorNotice } from "./Primitives";

export type DeliveryCreateKind = "release" | "environment" | "configuration";

export function CreateDeliveryModal({
  hub,
  objects,
  initialKind = "release",
  initialBindingId,
  initialTarget,
  close,
}: {
  hub: Hub;
  objects: DeliverySummaryItem[];
  initialKind?: DeliveryCreateKind;
  initialBindingId?: string;
  initialTarget?: { targetId: string; installationId: string };
  close: () => void;
}) {
  const project = hub.snapshot?.project;
  const releases = useMemo(() => objects.filter(o => o.kind === "release"), [objects]);
  const environments = useMemo(() => objects.filter(o => o.kind === "environment"), [objects]);

  const [kind, setKind] = useState<DeliveryCreateKind>(initialKind);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const [draft, setDraft] = useState<ReleaseDraft | null>(null);

  const [envId, setEnvId] = useState("");
  const [targetId, setTargetId] = useState(initialTarget?.targetId ?? "");
  const [installId, setInstallId] = useState(initialTarget?.installationId ?? "");
  const [registeredTargets, setRegisteredTargets] = useState<TargetListItemView[]>([]);

  const [bindingId, setBindingId] = useState(initialBindingId || environments[0]?.object_id || "");
  const [releaseId, setReleaseId] = useState(releases.length === 1 ? releases[0].object_id : "");
  const [expectedCfgRev, setExpectedCfgRev] = useState("0");
  const [configRevId, setConfigRevId] = useState(() => `cfg-${crypto.randomUUID()}`);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [secretValues, setSecretValues] = useState<Record<string, string>>({});
  const [configFileValues, setConfigFileValues] = useState<Record<string, EnvironmentConfigFileRef>>({});
  const [resources, setResources] = useState<ResourceVector | null>(null);
  const [reload, setReload] = useState(0);

  const [envDetail, setEnvDetail] = useState<Json | null>(null);
  const [relDetail, setRelDetail] = useState<Json | null>(null);
  const [hubSecrets, setHubSecrets] = useState<EnvironmentSecretView[]>([]);
  const [hubConfigFiles, setHubConfigFiles] = useState<EnvironmentConfigFileView[]>([]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  useEffect(() => {
    if (kind === "release" || !project) return;
    let active = true;
    void hub.query<TargetListView>(`/api/projects/${encodeURIComponent(project.project_id)}/targets`).then(data => {
      if (!active) return;
      setRegisteredTargets(data.items);
      if (!targetId && !installId && data.items.length > 0) {
        setTargetId(data.items[0].target_id);
        setInstallId(data.items[0].installation_id);
      }
    }).catch(() => { if (active) setRegisteredTargets([]); });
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
    void hub.query<Json>(base).then(data => {
      if (!active) return;
      setEnvDetail(data);
      if (data.config_revision != null) setExpectedCfgRev(String(data.config_revision));
    }).catch(() => { if (active) setEnvDetail(null); });
    void hub.query<EnvironmentSecretListView>(`${base}/secrets`).then(data => {
      if (active) setHubSecrets(data.items);
    }).catch(() => { if (active) setHubSecrets([]); });
    void hub.query<EnvironmentConfigFileListView>(`${base}/config-files`).then(data => {
      if (active) setHubConfigFiles(data.items);
    }).catch(() => { if (active) setHubConfigFiles([]); });
    return () => { active = false; };
  }, [kind, project?.project_id, bindingId, reload]);

  useEffect(() => {
    if (kind !== "configuration" || !project || !releaseId) { setRelDetail(null); return; }
    let active = true;
    setRelDetail(null);
    void hub.query<Json>(objectPath(project.project_id, "releases", releaseId)).then(data => {
      if (!active) return;
      setRelDetail(data);
      const val = (data.value as Json | undefined) ?? data;
      const runtime = (val.runtime as Json | undefined) ?? {};
      const pContract = (runtime.parameter_contract as Record<string, ParamSlotSpec> | undefined) ?? {};
      const verified = (val.verification_configuration as { parameters: Record<string, string> });
      const nextParams: Record<string, string> = {};
      for (const [k, slot] of Object.entries(pContract)) {
        nextParams[k] = verified.parameters[k] ?? slot.default ?? slot.allowed_values?.[0] ?? (slot.kind === "boolean" ? "false" : "");
      }
      setParamValues(nextParams);
    }).catch(() => { if (active) setRelDetail(null); });
    return () => { active = false; };
  }, [kind, project?.project_id, releaseId]);

  const relRuntime = ((relDetail?.value as Json | undefined)?.runtime as Json | undefined) ?? {};
  const paramContract = (relRuntime.parameter_contract as Record<string, ParamSlotSpec> | undefined) ?? {};
  const secretContract = (relRuntime.secret_reference_contract as Record<string, SecretSlotSpec> | undefined) ?? {};
  const configFileContract = (relRuntime.config_file_contract as Record<string, ConfigFileSlotSpec> | undefined) ?? {};

  const binding = envDetail?.value as Json | undefined;
  const observation = envDetail?.observation as Json | undefined;
  const target = registeredTargets.find(t => t.target_id === binding?.target_id && t.installation_id === binding?.installation_id);
  const current = !!target && observation?.executor_instance === target.executor_instance
    && observation?.generation === target.generation && envDetail?.observation_status === "current";
  const capacity = target?.capacity;

  useEffect(() => {
    setResources(null);
  }, [bindingId]);

  useEffect(() => {
    if (!capacity) return;
    setResources(prev => prev ?? {
      memory_mib: capacity.memory_mib,
      cpu_millicores: capacity.cpu_millicores,
      disk_bytes: capacity.disk_bytes,
      pids: capacity.pids,
      heavy_slots: 0,
      preview_slots: 0,
    });
  }, [capacity]);

  useEffect(() => {
    const active = hubSecrets.filter(item => !item.revoked_at);
    setSecretValues(prev => {
      const next = { ...prev };
      for (const [slotName, slot] of Object.entries(secretContract)) {
        if (next[slotName] && active.some(s => s.secret_ref === next[slotName] && s.kind === slot.kind)) continue;
        const matched = active.find(s => s.name === slotName && s.kind === slot.kind);
        if (matched) next[slotName] = matched.secret_ref;
      }
      return next;
    });
  }, [relDetail, hubSecrets]);

  useEffect(() => {
    setConfigFileValues(prev => {
      const next = { ...prev };
      for (const slotName of Object.keys(configFileContract)) {
        if (next[slotName] && hubConfigFiles.some(f => f.file_version_id === next[slotName].file_version_id)) continue;
        const matched = hubConfigFiles.find(f => f.slot_name === slotName);
        if (matched) {
          next[slotName] = { file_version_id: matched.file_version_id, content_sha256: matched.content_sha256 };
        }
      }
      return next;
    });
  }, [relDetail, hubConfigFiles]);

  if (!project) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    let route = "";
    let body: Record<string, unknown> = {};
    try {
      if (kind === "release") {
        if (!draft) throw new Error("请先完成发布验证");
        route = `/api/projects/${encodeURIComponent(project.project_id)}/releases`;
        body = draft;
      } else if (kind === "environment") {
        route = `/api/projects/${encodeURIComponent(project.project_id)}/environments`;
        body = {
          environment_id: envId.trim(),
          target_id: targetId.trim(),
          installation_id: installId.trim(),
        };
      } else {
        if (!bindingId || !releaseId) throw new Error("请先选择环境绑定与 Release");
        if (!capacity || !current || !resources) throw new Error("请刷新节点观察后重试");
        if (
          resources.memory_mib <= 0 || resources.cpu_millicores <= 0
          || resources.disk_bytes <= 0 || resources.pids <= 0
          || resources.memory_mib > capacity.memory_mib
          || resources.cpu_millicores > capacity.cpu_millicores
          || resources.disk_bytes > capacity.disk_bytes
          || resources.pids > capacity.pids
        ) {
          throw new Error("deployment_resources_out_of_bounds");
        }
        route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/configurations`;
        body = {
          release_id: releaseId,
          expected_config_revision: Number(expectedCfgRev),
          configuration: {
            config_revision_id: configRevId.trim(),
            parameters: paramValues,
            secret_refs: secretValues,
            config_files: configFileValues,
          },
          resources,
        };
      }
    } catch (reason) {
      setError(codeOf(reason));
      return;
    }

    setSubmitting(true);
    const outcome = await hub.command(route, body);
    setSubmitting(false);
    if (outcome.ok) close();
    else if (outcome.error) setError(outcome.error);
  };

  const disabledReason = hub.whyCannot("project.manage")
    ?? (kind === "release" && !draft ? "请先选用正式报告并完成发布验证" : undefined)
    ?? (kind === "configuration" && !current ? "请等待当前执行器回报并刷新" : undefined)
    ?? (kind === "configuration" && !relDetail ? "请先选择对应的 Release" : undefined)
    ?? (kind === "configuration" && (!bindingId || !releaseId) ? "当前项目需先具备环境绑定与 Release" : undefined);

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-delivery-create-title"
      onClick={e => { if (e.target === e.currentTarget && !submitting) close(); }}
    >
      <form className="ch-modal" style={{ width: "min(640px, 100%)" }} onSubmit={handleSubmit}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-delivery-create-title" className="ch-modal-title">
              {kind === "environment" ? "绑定目标环境" : kind === "release" ? "手动打包 Release" : "手动创建配置修订"}
            </h2>
            <span className="ch-field-hint">
              {kind === "environment"
                ? `项目：${project.name} · 将逻辑环境（如 staging / prod）绑定到已接入的远端节点`
                : `项目：${project.name} · 选择参数、Hub 密钥版本和环境配置文件`}
            </span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <div className="ch-preset-row">
            {([
              ["environment", "绑定目标环境"],
              ["release", "手动打包 Release"],
              ["configuration", "手动配置修订"],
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

          {kind === "release" && <ReleasePreparation hub={hub} setDraft={setDraft} />}

          {kind === "environment" && (
            <>
              <Callout tone="info">将项目逻辑环境绑定到已登记的远端目标与安装标识；已有环境不能直接改绑。</Callout>
              {registeredTargets.length > 0 && (
                <label className="ch-field">
                  <span className="ch-field-label">从已登记远端节点选择（自动回填目标 ID 与安装标识）</span>
                  <select
                    className="ch-select ch-input-mono"
                    value={targetId}
                    onChange={e => {
                      const picked = registeredTargets.find(t => t.target_id === e.target.value);
                      if (picked) {
                        setTargetId(picked.target_id);
                        setInstallId(picked.installation_id);
                      }
                    }}
                  >
                    <option value="">— 选择远端目标节点 —</option>
                    {registeredTargets.map(t => (
                      <option key={t.target_id} value={t.target_id}>
                        {t.target_id} · {t.platform} · 已绑 {t.binding_count} 个环境 · 版本 {t.generation} · {t.heartbeat_status} ({shortenId(t.installation_id, 12, 4)})
                      </option>
                    ))}
                  </select>
                  {(() => {
                    const picked = registeredTargets.find(t => t.target_id === targetId);
                    if (!picked) return null;
                    return (
                      <span className="ch-field-hint">
                        节点架构：{picked.platform} · 已绑定 {picked.binding_count} 个环境 · 总容量 {picked.capacity.memory_mib} MiB / {picked.capacity.cpu_millicores / 1000} 核 / {formatBytes(picked.capacity.disk_bytes)}
                      </span>
                    );
                  })()}
                </label>
              )}
              <label className="ch-field">
                <span className="ch-field-label">逻辑环境 ID</span>
                <input className="ch-input ch-input-mono" value={envId} onChange={e => setEnvId(e.target.value)} required maxLength={160} placeholder="例如 staging / prod" />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">已登记目标 ID</span>
                <input className="ch-input ch-input-mono" value={targetId} onChange={e => setTargetId(e.target.value)} required maxLength={160} placeholder="例如 target-..." />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">目标安装标识</span>
                <input className="ch-input ch-input-mono" value={installId} onChange={e => setInstallId(e.target.value)} required maxLength={160} placeholder="例如 install-..." />
              </label>
            </>
          )}

          {kind === "configuration" && (
            <DeliveryConfigFields
              hub={hub}
              projectId={project.project_id}
              environments={environments}
              releases={releases}
              bindingId={bindingId}
              setBindingId={setBindingId}
              releaseId={releaseId}
              setReleaseId={setReleaseId}
              expectedCfgRev={expectedCfgRev}
              setExpectedCfgRev={setExpectedCfgRev}
              configRevId={configRevId}
              setConfigRevId={setConfigRevId}
              envDetail={envDetail}
              paramContract={paramContract}
              secretContract={secretContract}
              configFileContract={configFileContract}
              hubSecrets={hubSecrets}
              hubConfigFiles={hubConfigFiles}
              paramValues={paramValues}
              setParamValues={setParamValues}
              secretValues={secretValues}
              setSecretValues={setSecretValues}
              configFileValues={configFileValues}
              setConfigFileValues={setConfigFileValues}
              resources={resources}
              setResources={setResources}
              capacity={capacity}
              current={current}
              refresh={() => setReload(n => n + 1)}
              onInputsCreated={() => setReload(n => n + 1)}
            />
          )}

          {error && <ErrorNotice code={error} prefix="提交未完成" />}
        </div>

        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !hub.can("project.manage") || !!disabledReason}
            disabledReason={disabledReason}
          >
            {submitting ? "正在提交…" : kind === "release" ? "创建 Release" : kind === "environment" ? "绑定环境" : "创建配置修订"}
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
