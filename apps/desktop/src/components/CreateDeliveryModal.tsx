import { useEffect, useMemo, useState } from "react";
import { bodyOf, codeOf, objectPath, taskPath } from "../api";
import { shortenId } from "../lib/format";
import type {
  DeliveryObject, Json, TargetListItemView, TargetListView, VerificationListView, VerificationSummaryItem, VerificationView,
} from "../types";
import type { Hub } from "../useHub";
import { DeliveryConfigFields, type ParamSlotSpec } from "./DeliveryConfigFields";
import { IconCheck, IconClose, IconCode } from "./Icons";
import { ActionButton, Callout, ErrorNotice, StatusBadge } from "./Primitives";

export type DeliveryCreateKind = "release" | "environment" | "configuration";

const VERIFICATION_REFS_TEMPLATE = JSON.stringify([
  {
    kind: "evidence",
    object_id: "verification-replace-with-report-id",
    revision: "p2-verification-r1",
    authority: "integration",
    digest: "sha256:0000000000000000000000000000000000000000000000000000000000000000",
    digest_algorithm: "sha256",
  },
], null, 2);

function parseStringMap(text: string): Record<string, string> {
  const parsed = bodyOf(JSON.parse(text));
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(parsed)) {
    if (typeof v !== "string") throw new Error(`字段 ${k} 的值必须为字符串`);
    out[k] = v;
  }
  return out;
}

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

  // Release form
  const [buildOpId, setBuildOpId] = useState("");
  const [variantDigest, setVariantDigest] = useState("");
  const [verRefsText, setVerRefsText] = useState("");
  const [verCfgId, setVerCfgId] = useState("verify-cfg-r1");
  const [verParamsText, setVerParamsText] = useState("{}");
  const [verSecretsText, setVerSecretsText] = useState("{}");
  const [helperTaskId, setHelperTaskId] = useState(() => hub.tasks[0]?.task_id ?? "");
  const [taskVerifications, setTaskVerifications] = useState<VerificationSummaryItem[]>([]);

  // Environment form
  const [envId, setEnvId] = useState("");
  const [targetId, setTargetId] = useState(initialTarget?.targetId ?? "");
  const [installId, setInstallId] = useState(initialTarget?.installationId ?? "");
  const [registeredTargets, setRegisteredTargets] = useState<TargetListItemView[]>([]);

  // Configuration form
  const [bindingId, setBindingId] = useState(initialBindingId || environments[0]?.object_id || "");
  const [releaseId, setReleaseId] = useState(releases[0]?.object_id || "");
  const [expectedCfgRev, setExpectedCfgRev] = useState("0");
  const [configRevId, setConfigRevId] = useState("");
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [secretValues, setSecretValues] = useState<Record<string, string>>({});
  const [extraParamsText, setExtraParamsText] = useState("{}");
  const [extraSecretsText, setExtraSecretsText] = useState("{}");
  const [memoryMib, setMemoryMib] = useState("512");
  const [cpuMillicores, setCpuMillicores] = useState("1000");
  const [diskBytes, setDiskBytes] = useState(String(1024 * 1024 * 1024));
  const [pids, setPids] = useState("256");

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
    if (kind !== "environment" || !project) return;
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
  }, [kind, project?.project_id]);

  useEffect(() => {
    if (kind !== "release" || !helperTaskId) { setTaskVerifications([]); return; }
    let active = true;
    void hub.query<VerificationListView>(`${taskPath(helperTaskId)}/verifications`).then(data => {
      if (active) setTaskVerifications(data.items);
    }).catch(() => { if (active) setTaskVerifications([]); });
    return () => { active = false; };
  }, [kind, helperTaskId]);

  const appendVerificationRef = (item: VerificationSummaryItem) => {
    let existing: unknown[] = [];
    if (verRefsText.trim()) {
      try {
        const parsed = JSON.parse(verRefsText);
        if (Array.isArray(parsed)) existing = parsed;
      } catch { /* replace invalid draft */ }
    }
    const already = existing.some(
      entry => typeof entry === "object" && entry !== null
        && (entry as Record<string, unknown>).object_id === item.evidence_ref.object_id,
    );
    const next = already ? existing : [...existing, item.evidence_ref];
    setVerRefsText(JSON.stringify(next, null, 2));
    if (!buildOpId && helperTaskId) {
      void hub.query<VerificationView>(
        `${taskPath(helperTaskId)}/verifications/${encodeURIComponent(item.report_id)}`,
      ).then(detail => {
        if (detail.report.build_operation_id) setBuildOpId(detail.report.build_operation_id);
      }).catch(() => {});
    }
  };

  useEffect(() => {
    if (kind !== "configuration" || !project || !bindingId) { setEnvDetail(null); return; }
    let active = true;
    void hub.query<Json>(objectPath(project.project_id, "environments", bindingId)).then(data => {
      if (!active) return;
      setEnvDetail(data);
      if (data.config_revision != null) setExpectedCfgRev(String(data.config_revision));
    }).catch(() => { if (active) setEnvDetail(null); });
    return () => { active = false; };
  }, [kind, project?.project_id, bindingId]);

  useEffect(() => {
    if (kind !== "configuration" || !project || !releaseId) { setRelDetail(null); return; }
    let active = true;
    void hub.query<Json>(objectPath(project.project_id, "releases", releaseId)).then(data => {
      if (!active) return;
      setRelDetail(data);
      const val = (data.value as Json | undefined) ?? data;
      const runtime = (val.runtime as Json | undefined) ?? {};
      const pContract = (runtime.parameter_contract as Record<string, ParamSlotSpec> | undefined) ?? {};
      const sContract = (runtime.secret_reference_contract as Record<string, unknown> | undefined) ?? {};
      const nextParams: Record<string, string> = {};
      for (const [k, slot] of Object.entries(pContract)) {
        nextParams[k] = slot.default ?? slot.allowed_values?.[0] ?? (slot.kind === "boolean" ? "false" : "");
      }
      const nextSecrets: Record<string, string> = {};
      for (const k of Object.keys(sContract)) nextSecrets[k] = "";
      setParamValues(nextParams);
      setSecretValues(nextSecrets);
    }).catch(() => { if (active) setRelDetail(null); });
    return () => { active = false; };
  }, [kind, project?.project_id, releaseId]);

  const relRuntime = ((relDetail?.value as Json | undefined)?.runtime as Json | undefined) ?? {};
  const paramContract = (relRuntime.parameter_contract as Record<string, ParamSlotSpec> | undefined) ?? {};
  const secretContract = (relRuntime.secret_reference_contract as Record<string, { service: string; target: string }> | undefined) ?? {};
  const availableSecretRefs = ((envDetail?.observation as Json | undefined)?.available_secret_refs as string[] | undefined) ?? [];

  const refsValid = useMemo(() => {
    if (kind !== "release" || !verRefsText.trim()) return null;
    try {
      const parsed = JSON.parse(verRefsText);
      if (!Array.isArray(parsed) || parsed.length === 0) return { ok: false, message: "必须为非空 JSON 数组" };
      return { ok: true, message: `已解析 ${parsed.length} 项验证引用` };
    } catch (reason) {
      return { ok: false, message: codeOf(reason) };
    }
  }, [kind, verRefsText]);

  if (!project) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    let route = "";
    let body: Record<string, unknown> = {};
    try {
      if (kind === "release") {
        const refs = JSON.parse(verRefsText);
        if (!Array.isArray(refs) || refs.length === 0) throw new Error("verification_refs 必须为非空数组");
        route = `/api/projects/${encodeURIComponent(project.project_id)}/releases`;
        body = {
          build_operation_id: buildOpId.trim(),
          variant_digest: variantDigest.trim(),
          verification_refs: refs,
          verification_configuration: {
            config_revision_id: verCfgId.trim(),
            parameters: parseStringMap(verParamsText),
            secret_refs: parseStringMap(verSecretsText),
          },
        };
      } else if (kind === "environment") {
        route = `/api/projects/${encodeURIComponent(project.project_id)}/environments`;
        body = {
          environment_id: envId.trim(),
          target_id: targetId.trim(),
          installation_id: installId.trim(),
        };
      } else {
        if (!bindingId || !releaseId) throw new Error("请先选择环境绑定与 Release");
        const parameters = { ...parseStringMap(extraParamsText), ...paramValues };
        const secretRefs = { ...parseStringMap(extraSecretsText), ...secretValues };
        route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/configurations`;
        body = {
          release_id: releaseId,
          expected_config_revision: Number(expectedCfgRev),
          configuration: {
            config_revision_id: configRevId.trim(),
            parameters,
            secret_refs: secretRefs,
          },
          resources: {
            memory_mib: Number(memoryMib),
            cpu_millicores: Number(cpuMillicores),
            disk_bytes: Number(diskBytes),
            pids: Number(pids),
          },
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
    ?? (kind === "release" && refsValid && !refsValid.ok ? refsValid.message : undefined)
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
            <h2 id="ch-delivery-create-title" className="ch-modal-title">新建交付对象</h2>
            <span className="ch-field-hint">项目：{project.name} · 仅提交引用、参数与脱敏 Secret 引用，不含明文秘密</span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <div className="ch-preset-row">
            {([
              ["release", "创建 Release"],
              ["environment", "绑定目标环境"],
              ["configuration", "创建配置修订"],
            ] as const).map(([k, label]) => (
              <button
                key={k}
                type="button"
                className={`ch-preset-btn ${kind === k ? "active" : ""}`}
                onClick={() => { setKind(k); setError(""); }}
              >
                {label}
              </button>
            ))}
          </div>

          {kind === "release" && (
            <>
              <div className="ch-form-row">
                <label className="ch-field">
                  <span className="ch-field-label">构建原操作 ID (`build_operation_id`)</span>
                  <input className="ch-input ch-input-mono" value={buildOpId} onChange={e => setBuildOpId(e.target.value)} required placeholder="build-operation-..." />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">变体摘要 (`variant_digest`)</span>
                  <input className="ch-input ch-input-mono" value={variantDigest} onChange={e => setVariantDigest(e.target.value)} required placeholder="sha256:..." />
                </label>
              </div>

              <div className="ch-field">
                <div className="ch-field-label">
                  <span>适用验证证据引用列表 (`verification_refs` JSON 数组)</span>
                  <button type="button" className="ch-btn ch-btn-sm" onClick={() => setVerRefsText(VERIFICATION_REFS_TEMPLATE)}>
                    <IconCode size={12} />
                    <span>填入示例骨架</span>
                  </button>
                </div>
                {hub.tasks.length > 0 && (
                  <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                      <span className="ch-muted" style={{ fontSize: 12 }}>从任务验收报告一键装配：</span>
                      <select
                        className="ch-select"
                        style={{ flex: 1, minWidth: 180 }}
                        value={helperTaskId}
                        onChange={e => setHelperTaskId(e.target.value)}
                      >
                        {hub.tasks.map(t => (
                          <option key={t.task_id} value={t.task_id}>
                            {t.declaration.title} ({shortenId(t.task_id, 10, 4)})
                          </option>
                        ))}
                      </select>
                    </div>
                    {taskVerifications.length > 0 ? (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {taskVerifications.map(item => (
                          <button
                            key={item.report_id}
                            type="button"
                            className="ch-preset-btn"
                            onClick={() => appendVerificationRef(item)}
                            title={`追加 ${item.evidence_ref.object_id} 并尝试回填 build_operation_id`}
                          >
                            <StatusBadge value={item.result} />
                            <span className="ch-mono">{shortenId(item.report_id, 12, 5)}</span>
                            <span>+ 填入</span>
                          </button>
                        ))}
                      </div>
                    ) : (
                      <span className="ch-field-hint">该任务尚无已登记的正式验收报告。</span>
                    )}
                  </div>
                )}
                <textarea className="ch-textarea ch-input-mono" rows={6} spellCheck={false} value={verRefsText} onChange={e => setVerRefsText(e.target.value)} required placeholder="粘贴包含必需正式检查及 artifact_runtime 证据的 EngineeringRef 数组" />
                {refsValid && (
                  <span className={`ch-valid-pill ${refsValid.ok ? "ok" : "bad"}`}>
                    {refsValid.ok && <IconCheck size={12} />}
                    <span>{refsValid.message}</span>
                  </span>
                )}
              </div>

              <label className="ch-field">
                <span className="ch-field-label">验证运行配置标识 (`verification_configuration.config_revision_id`)</span>
                <input className="ch-input ch-input-mono" value={verCfgId} onChange={e => setVerCfgId(e.target.value)} required />
              </label>

              <div className="ch-form-row">
                <label className="ch-field">
                  <span className="ch-field-label">验证参数 (`parameters` JSON)</span>
                  <textarea className="ch-textarea ch-input-mono" rows={3} spellCheck={false} value={verParamsText} onChange={e => setVerParamsText(e.target.value)} required />
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">验证 Secret 引用 (`secret_refs` JSON)</span>
                  <textarea className="ch-textarea ch-input-mono" rows={3} spellCheck={false} value={verSecretsText} onChange={e => setVerSecretsText(e.target.value)} required />
                </label>
              </div>
            </>
          )}

          {kind === "environment" && (
            <>
              <Callout tone="info">将项目逻辑环境绑定到已受控登记的远端目标与安装标识；已有环境不能静默改绑。</Callout>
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
                        {t.target_id} · gen {t.generation} · {t.heartbeat_status} ({shortenId(t.installation_id, 12, 4)})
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
              extraParamsText={extraParamsText}
              setExtraParamsText={setExtraParamsText}
              extraSecretsText={extraSecretsText}
              setExtraSecretsText={setExtraSecretsText}
              memoryMib={memoryMib}
              setMemoryMib={setMemoryMib}
              cpuMillicores={cpuMillicores}
              setCpuMillicores={setCpuMillicores}
              diskBytes={diskBytes}
              setDiskBytes={setDiskBytes}
              pids={pids}
              setPids={setPids}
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
            {submitting ? "正在提交并等待回执…" : kind === "release" ? "创建 Release" : kind === "environment" ? "绑定环境" : "创建配置修订"}
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
