import { useState } from "react";
import { ModalShell } from "./ModalShell";
import { ActionButton, ErrorNotice } from "./Primitives";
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

  const trimmedId = projectId.trim();
  const trimmedName = name.trim();
  const idInvalid = Boolean(trimmedId && !PROJECT_ID_RE.test(trimmedId));
  const createLock = "POST:/api/projects";
  const disabledReason = !hub.connectedLive
    ? "需保持实时连接状态才能创建项目"
    : hub.isBusy(createLock)
      ? "正在创建项目，请稍候"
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
    }, "POST", { lockKey: createLock, suppressErrorToast: true });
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

  const isDirty = projectId.trim() !== "" || name.trim() !== "" || !grantOwnerDev;

  return (
    <ModalShell
      title="新建项目"
      titleId="ch-create-project-title"
      size="sm"
      asForm
      onSubmit={handleSubmit}
      dirty={isDirty}
      busy={submitting}
      onClose={close}
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" onClick={requestClose} disabled={submitting}>取消</button>
          <ActionButton type="submit" variant="primary" disabled={submitting || !!disabledReason} disabledReason={disabledReason}>
            {submitting ? "正在创建项目…" : "创建并进入项目"}
          </ActionButton>
        </>
      )}
    >
      <label className="ch-field">
        <span className="ch-field-label">项目 ID</span>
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
          <div>同时授予开发权限（推荐）</div>
          <div className="ch-field-hint">
            勾选后可直接写入代码、提交候选和发起构建。
          </div>
        </div>
      </label>

      {error && <ErrorNotice code={error} prefix="创建项目失败" />}
    </ModalShell>
  );
}
