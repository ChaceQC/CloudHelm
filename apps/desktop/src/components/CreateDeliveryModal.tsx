import { useEffect, useMemo, useState } from "react";
import { codeOf, objectPath } from "../api";
import { shortenId } from "../lib/format";
import type {
  DeliveryObject, Json, TargetListItemView, TargetListView,
} from "../types";
import type { Hub } from "../useHub";
import { DeliveryConfigFields, type ParamSlotSpec } from "./DeliveryConfigFields";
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
  objects: DeliveryObject[];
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

  // Environment form
  const [envId, setEnvId] = useState("");
  const [targetId, setTargetId] = useState(initialTarget?.targetId ?? "");
  const [installId, setInstallId] = useState(initialTarget?.installationId ?? "");
  const [registeredTargets, setRegisteredTargets] = useState<TargetListItemView[]>([]);

  // Configuration form
  const [bindingId, setBindingId] = useState(initialBindingId || environments[0]?.object_id || "");
  const [releaseId, setReleaseId] = useState(releases.length === 1 ? releases[0].object_id : "");
  const [expectedCfgRev, setExpectedCfgRev] = useState("0");
  const [configRevId, setConfigRevId] = useState(() => `cfg-${crypto.randomUUID()}`);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [secretValues, setSecretValues] = useState<Record<string, string>>({});
  const [reload, setReload] = useState(0);

  // Dynamic fetched metadata for configuration form
  const [envDetail, setEnvDetail] = useState<Json | null>(null);
  const [relDetail, setRelDetail] = useState<Json | null>(null);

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
    if (kind !== "configuration" || !project || !bindingId) { setEnvDetail(null); return; }
    let active = true;
    setEnvDetail(null);
    void hub.query<Json>(objectPath(project.project_id, "environments", bindingId)).then(data => {
      if (!active) return;
      setEnvDetail(data);
      if (data.config_revision != null) setExpectedCfgRev(String(data.config_revision));
    }).catch(() => { if (active) setEnvDetail(null); });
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
  const secretContract = (relRuntime.secret_reference_contract as Record<string, { service: string; target: string }> | undefined) ?? {};
  const availableSecretRefs = ((envDetail?.observation as Json | undefined)?.available_secret_refs as string[] | undefined) ?? [];

  const binding = envDetail?.value as Json | undefined;
  const observation = envDetail?.observation as Json | undefined;
  const target = registeredTargets.find(t => t.target_id === binding?.target_id && t.installation_id === binding?.installation_id);
  const current = !!target && observation?.executor_instance === target.executor_instance
    && observation?.generation === target.generation && envDetail?.observation_status === "current";
  const capacity = target?.capacity;

  useEffect(() => {
    const verified = ((relDetail?.value as Json | undefined)?.verification_configuration as
      { secret_refs: Record<string, string> } | undefined)?.secret_refs;
    const observed = (envDetail?.observation as Json | undefined)?.available_secret_refs as string[] | undefined;
    const selected: Record<string, string> = {};
    for (const [slot, ref] of Object.entries(verified ?? {})) {
      if (observed?.includes(ref)) selected[slot] = ref;
    }
    setSecretValues(selected);
  }, [relDetail, envDetail]);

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
        if (!capacity || !current) throw new Error("请刷新节点观察后重试");
        route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/configurations`;
        body = {
          release_id: releaseId,
          expected_config_revision: Number(expectedCfgRev),
          configuration: {
            config_revision_id: configRevId.trim(),
            parameters: paramValues,
            secret_refs: secretValues,
          },
          resources: capacity,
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
                : `项目：${project.name} · 仅提交参数与密钥引用，不包含明文密钥`}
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
                        {t.target_id} · 版本 {t.generation} · {t.heartbeat_status} ({shortenId(t.installation_id, 12, 4)})
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <label className="ch-field">
                <span className="ch-field-label">逻辑环境 ID (`environment_id`)</span>
                <input className="ch-input ch-input-mono" value={envId} onChange={e => setEnvId(e.target.value)} required maxLength={160} placeholder="例如 staging / prod-notes" />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">已登记目标 ID (`target_id`)</span>
                <input className="ch-input ch-input-mono" value={targetId} onChange={e => setTargetId(e.target.value)} required maxLength={160} placeholder="例如 target-..." />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">目标安装标识 (`installation_id`)</span>
                <input className="ch-input ch-input-mono" value={installId} onChange={e => setInstallId(e.target.value)} required maxLength={160} placeholder="例如 install-..." />
              </label>
            </>
          )}

          {kind === "configuration" && (
            <DeliveryConfigFields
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
              availableSecretRefs={availableSecretRefs}
              paramValues={paramValues}
              setParamValues={setParamValues}
              secretValues={secretValues}
              setSecretValues={setSecretValues}
              capacity={capacity}
              current={current}
              refresh={() => setReload(n => n + 1)}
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
