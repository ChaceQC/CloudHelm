import { useEffect, useState } from "react";
import { IconClose } from "./Icons";
import { ActionButton, Callout, ErrorNotice } from "./Primitives";
import type { Hub } from "../useHub";

const PROJECT_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;

export function CreateProjectModal({
  hub,
  close,
}: {
  hub: Hub;
  close: () => void;
}) {
  const [projectId, setProjectId] = useState("");
  const [name, setName] = useState("");
  const [grantOwnerDev, setGrantOwnerDev] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !submitting) close();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [submitting, close]);

  const trimmedId = projectId.trim();
  const trimmedName = name.trim();
  const idInvalid = Boolean(trimmedId && !PROJECT_ID_RE.test(trimmedId));
  const disabledReason = hub.connection !== "live"
    ? "需保持实时连接状态才能创建项目"
    : hub.busy
      ? "当前有命令正在执行"
      : !trimmedId
        ? "请填写项目唯一 ID"
        : idInvalid
          ? "项目 ID 仅允许字母、数字及 . _ - 且以字母或数字开头"
          : !trimmedName
            ? "请填写项目名称"
            : undefined;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (disabledReason) return;
    setError("");
    setSubmitting(true);
    const outcome = await hub.command("/api/projects", {
      project_id: trimmedId,
      name: trimmedName,
      grant_owner_developer: grantOwnerDev,
    });
    if (outcome.ok) {
      try {
        await hub.reloadProjects(trimmedId);
      } catch { /* snapshot refresh will handle */ }
      setSubmitting(false);
      close();
    } else {
      setSubmitting(false);
      if (outcome.error) setError(outcome.error);
    }
  };

  return (
    <div
      className="ch-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="ch-create-project-title"
      onClick={e => { if (e.target === e.currentTarget && !submitting) close(); }}
    >
      <form className="ch-modal" style={{ width: "min(480px, 100%)" }} onSubmit={handleSubmit}>
        <div className="ch-modal-head">
          <div>
            <h2 id="ch-create-project-title" className="ch-modal-title">新建项目</h2>
            <span className="ch-field-hint">创建归属当前登录用户的独立项目与隔离同步流</span>
          </div>
          <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={close} disabled={submitting} aria-label="关闭">
            <IconClose size={15} />
          </button>
        </div>

        <div className="ch-modal-body">
          <label className="ch-field">
            <span className="ch-field-label">项目 ID (`project_id`)</span>
            <input
              className="ch-input ch-input-mono"
              value={projectId}
              onChange={e => setProjectId(e.target.value)}
              required
              maxLength={128}
              placeholder="例如 proj-notes-prod"
            />
            {idInvalid && <span className="ch-field-hint" style={{ color: "var(--danger-fg)" }}>仅允许字母、数字及 . _ - 且以字母或数字开头</span>}
          </label>

          <label className="ch-field">
            <span className="ch-field-label">项目展示名称</span>
            <input
              className="ch-input"
              value={name}
              onChange={e => setName(e.target.value)}
              required
              maxLength={160}
              placeholder="例如 CloudHelm 演示项目"
            />
          </label>

          <label className="ch-check">
            <input type="checkbox" checked={grantOwnerDev} onChange={e => setGrantOwnerDev(e.target.checked)} />
            <div>
              <div>同时为当前创建人授予 developer 角色（推荐）</div>
              <div className="ch-field-hint">
                owner 默认仅有项目管理与查询权限；勾选后自动经正式授权事务补授 workspace.write / candidate.submit / operation.request，创建后即可直接推进开发与构建。
              </div>
            </div>
          </label>

          <Callout tone="info">创建成功后将自动切换到新项目，您随时可在「成员权限」页继续授予或撤销其它成员角色。</Callout>

          {error && <ErrorNotice code={error} prefix="创建项目失败" />}
        </div>

        <div className="ch-modal-foot">
          <button type="button" className="ch-btn" onClick={close} disabled={submitting}>取消</button>
          <ActionButton type="submit" variant="primary" disabled={submitting || !!disabledReason} disabledReason={disabledReason}>
            {submitting ? "正在创建项目…" : "创建并进入项目"}
          </ActionButton>
        </div>
      </form>
    </div>
  );
}
