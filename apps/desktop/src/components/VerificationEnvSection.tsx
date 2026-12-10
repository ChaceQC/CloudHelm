import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { IconCheck, IconCopy, IconPlus, IconRefresh } from "./Icons";
import { ActionButton, ErrorNotice, IdChip, TimeText } from "./Primitives";
import type { VerificationEnvironmentListView, VerificationEnvironmentView } from "../types";
import type { Hub } from "../useHub";

export function VerificationEnvSection({
  hub,
  projectId,
}: {
  hub: Hub;
  projectId: string;
}) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<VerificationEnvironmentView[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const [envId, setEnvId] = useState("wsl-verify-env-1");
  const [revision, setRevision] = useState("r1");
  const [description, setDescription] = useState("WSL Ubuntu 24.04 隔离候选验收环境");
  const [scopeText, setScopeText] = useState("wsl_isolated_candidate");
  const [submitting, setSubmitting] = useState(false);
  const [createError, setCreateError] = useState("");
  const [copiedId, setCopiedId] = useState("");

  const loadEnvs = () => {
    if (!hub.generation || !projectId) return;
    setLoading(true);
    setError("");
    void hub.query<VerificationEnvironmentListView>(
      `/api/projects/${encodeURIComponent(projectId)}/verification-environments`,
    ).then(
      data => { setItems(data.items); setLoading(false); },
      reason => {
        setLoading(false);
        if (!sessionChanged(reason)) setError(codeOf(reason));
      },
    );
  };

  useEffect(() => {
    if (open) loadEnvs();
  }, [open, projectId, hub.generation]);

  const handleRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!envId.trim() || !description.trim()) return;
    setCreateError("");
    setSubmitting(true);
    const supportScope = scopeText
      .split(",")
      .map(s => s.trim())
      .filter(Boolean);
    const outcome = await hub.command(
      `/api/projects/${encodeURIComponent(projectId)}/verification-environments`,
      {
        environment_id: envId.trim(),
        revision: revision.trim() || "r1",
        description: description.trim(),
        support_scope: supportScope.length > 0 ? supportScope : ["wsl_isolated_candidate"],
      },
    );
    setSubmitting(false);
    if (outcome.ok) loadEnvs();
    else if (outcome.error) setCreateError(outcome.error);
  };

  const canRegister = hub.can("fact.archive");

  return (
    <div className="ch-card">
      <div className="ch-section-head">
        <div>
          <strong style={{ fontSize: 13 }}>项目验证环境元数据（固定候选前置引用）</strong>
          <p className="ch-muted">登记并复用受控验证环境引用 (`environment_ref`)，用于固定开发候选与正式验收适用性校验。</p>
        </div>
        <button type="button" className="ch-btn ch-btn-sm" onClick={() => setOpen(v => !v)}>
          {open ? "收起" : `管理验证环境${items.length > 0 ? ` (${items.length})` : ""}`}
        </button>
      </div>

      {open && (
        <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
          <form className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }} onSubmit={handleRegister}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <strong style={{ fontSize: 12 }}>登记新验证环境</strong>
              <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={loadEnvs}>
                <IconRefresh size={11} />
                <span>{loading ? "刷新中…" : "刷新列表"}</span>
              </button>
            </div>
            <div className="ch-form-row-3">
              <label className="ch-field">
                <span className="ch-field-label">环境 ID (`environment_id`)</span>
                <input className="ch-input ch-input-mono" value={envId} onChange={e => setEnvId(e.target.value)} required maxLength={120} />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">修订 (`revision`)</span>
                <input className="ch-input ch-input-mono" value={revision} onChange={e => setRevision(e.target.value)} required maxLength={64} />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">支持范围（逗号分隔）</span>
                <input className="ch-input ch-input-mono" value={scopeText} onChange={e => setScopeText(e.target.value)} required />
              </label>
            </div>
            <label className="ch-field">
              <span className="ch-field-label">环境说明 (`description`)</span>
              <input className="ch-input" value={description} onChange={e => setDescription(e.target.value)} required maxLength={400} />
            </label>
            {createError && <ErrorNotice code={createError} prefix="登记验证环境失败" />}
            <div style={{ display: "flex", justifyContent: "flex-end" }}>
              <ActionButton
                type="submit"
                size="sm"
                variant="primary"
                disabled={submitting || !canRegister}
                disabledReason={hub.whyCannot("fact.archive")}
              >
                <IconPlus size={12} />
                <span>{submitting ? "登记中…" : "登记验证环境"}</span>
              </ActionButton>
            </div>
          </form>

          {error && <ErrorNotice code={error} prefix="查询验证环境列表失败" />}

          {items.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {items.map(item => {
                const key = `${item.reference.object_id}:${item.reference.revision}`;
                return (
                  <div className="ch-card-subtle" key={key} style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
                    <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                        <IdChip value={item.reference.object_id} label="环境" />
                        <span className="ch-code-tag">{item.reference.revision}</span>
                        {item.support_scope.map(s => <span className="ch-code-tag" key={s}>{s}</span>)}
                      </div>
                      <span className="ch-muted" style={{ fontSize: 12 }}>
                        {item.description} · <TimeText value={item.observed_at_utc} />
                      </span>
                    </div>
                    <button
                      type="button"
                      className="ch-btn ch-btn-sm"
                      onClick={() => {
                        void navigator.clipboard?.writeText(JSON.stringify(item.reference, null, 2))
                          .then(() => { setCopiedId(key); setTimeout(() => setCopiedId(""), 1400); })
                          .catch(() => {});
                      }}
                    >
                      {copiedId === key ? <IconCheck size={12} /> : <IconCopy size={12} />}
                      <span>{copiedId === key ? "已复制引用" : "复制 environment_ref"}</span>
                    </button>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
