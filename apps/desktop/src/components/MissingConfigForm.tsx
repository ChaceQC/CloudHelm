import { useMemo, useState } from "react";
import type {
  InboxConfigNeeded, MissingParameterSlot, PrepareDeploymentResult,
} from "../types";
import type { Hub } from "../useHub";
import { ActionButton, ErrorNotice } from "./Primitives";

export function MissingConfigForm({
  hub,
  projectId,
  bindingId,
  releaseId,
  missingParameters,
  missingSecretSlots,
  availableSecretRefs,
  disabledReason,
  submitLabel = "保存并生成计划",
  onPrepared,
}: {
  hub: Hub;
  projectId: string;
  bindingId: string;
  releaseId: string;
  missingParameters: MissingParameterSlot[];
  missingSecretSlots: InboxConfigNeeded["missing_secret_slots"];
  availableSecretRefs: string[];
  disabledReason?: string;
  submitLabel?: string;
  onPrepared?: (result: PrepareDeploymentResult) => void;
}) {
  const secretSlots = missingSecretSlots ?? [];
  const [params, setParams] = useState<Record<string, string>>(() => {
    const init: Record<string, string> = {};
    for (const slot of missingParameters) {
      init[slot.name] = slot.allowed_values?.[0] ?? (slot.kind === "boolean" ? "false" : "");
    }
    return init;
  });
  const [secrets, setSecrets] = useState<Record<string, string>>({});
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  const incomplete = useMemo(() => {
    for (const slot of missingParameters) {
      if (!(params[slot.name] ?? "").trim()) return `请填写参数 ${slot.name}`;
    }
    for (const slot of secretSlots) {
      if (!(secrets[slot.name] ?? "").trim()) return `请为密钥槽位 ${slot.name} 选择引用`;
    }
    return undefined;
  }, [missingParameters, secretSlots, params, secrets]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (disabledReason || incomplete) return;
    setError("");
    setSubmitting(true);
    const route = `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}/prepare-deployment`;
    const outcome = await hub.command(route, {
      release_id: releaseId,
      parameters: params,
      secret_refs: secrets,
    });
    setSubmitting(false);
    if (outcome.ok && outcome.receipt) {
      const result = outcome.receipt.result as unknown as PrepareDeploymentResult;
      if (result.outcome === "planned") {
        void hub.refreshInbox();
        onPrepared?.(result);
      } else if (result.outcome === "config_needed") {
        setError("仍有缺失的参数或密钥引用，请检查后重试");
        onPrepared?.(result);
      } else {
        setError(result.code || "生成部署计划未通过");
      }
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  return (
    <form className="ch-form-stack" onSubmit={handleSubmit}>
      <div className="ch-kv-grid">
        {missingParameters.map(slot => (
          <label className="ch-field" key={slot.name}>
            <span className="ch-field-label">
              {slot.name} <span className="ch-muted">({slot.service} · {slot.kind})</span>
            </span>
            {slot.allowed_values && slot.allowed_values.length > 0 ? (
              <select
                className="ch-select"
                value={params[slot.name] ?? ""}
                onChange={e => setParams(prev => ({ ...prev, [slot.name]: e.target.value }))}
                required
              >
                {slot.allowed_values.map(val => <option key={val} value={val}>{val}</option>)}
              </select>
            ) : slot.kind === "boolean" ? (
              <select
                className="ch-select"
                value={params[slot.name] ?? "false"}
                onChange={e => setParams(prev => ({ ...prev, [slot.name]: e.target.value }))}
                required
              >
                <option value="false">false</option>
                <option value="true">true</option>
              </select>
            ) : (
              <input
                className="ch-input ch-input-mono"
                type={slot.kind === "integer" ? "number" : "text"}
                min={slot.min_value ?? undefined}
                max={slot.max_value ?? undefined}
                value={params[slot.name] ?? ""}
                onChange={e => setParams(prev => ({ ...prev, [slot.name]: e.target.value }))}
                placeholder={slot.kind === "url" ? "https://..." : "请输入参数值"}
                required
              />
            )}
          </label>
        ))}

        {secretSlots.map(slot => {
          const choices = (slot.available_secret_refs?.length ? slot.available_secret_refs : availableSecretRefs) ?? [];
          return (
            <label className="ch-field" key={slot.name}>
              <span className="ch-field-label">
                密钥槽位：{slot.name} <span className="ch-muted">({slot.service})</span>
              </span>
              {choices.length > 0 ? (
                <select
                  className="ch-select ch-input-mono"
                  value={secrets[slot.name] ?? ""}
                  onChange={e => setSecrets(prev => ({ ...prev, [slot.name]: e.target.value }))}
                  required
                >
                  <option value="">请选择节点已提供的密钥引用…</option>
                  {choices.map(ref => <option key={ref} value={ref}>{ref}</option>)}
                </select>
              ) : (
                <span className="ch-muted">节点尚未上报可用密钥引用，请先在目标机配置对应凭据。</span>
              )}
            </label>
          );
        })}
      </div>

      {error && <ErrorNotice code={error} prefix="生成部署计划失败" />}

      <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
        <ActionButton
          type="submit"
          size="sm"
          variant="primary"
          disabled={submitting || !!disabledReason || !!incomplete}
          disabledReason={disabledReason ?? incomplete}
        >
          {submitting ? "正在生成并预检…" : submitLabel}
        </ActionButton>
      </div>
    </form>
  );
}
