import { useState } from "react";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import type { VerificationEnvironmentListView } from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown, IconPlus, IconRefresh } from "./Icons";
import { ActionButton, ErrorNotice, IdChip, TimeText } from "./Primitives";

const SCOPE_LABELS: Record<string, string> = {
  reference_http: "HTTP 接口检查",
  commands: "命令验收",
  human_test: "人工测试",
  build: "构建验证",
};

export function VerificationEnvSection({
  hub,
  projectId,
}: {
  hub: Hub;
  projectId: string;
}) {
  const [open, setOpen] = useState(false);
  const [envId, setEnvId] = useState("verify-env-1");
  const [revision, setRevision] = useState("r1");
  const [description, setDescription] = useState("隔离候选验收环境");
  const [scopeText, setScopeText] = useState("reference_http");

  const registerAction = useCommandAction(hub);
  const registerLockKey = `project:${projectId}:verification-env`;
  const submitting = registerAction.isRunning("register");
  const canRegister = hub.can("fact.archive", registerLockKey);

  const envQuery = useScopedQuery<VerificationEnvironmentListView>({
    hub,
    route: `/api/projects/${encodeURIComponent(projectId)}/verification-environments`,
    enabled: open && Boolean(projectId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0verify-envs`,
  });

  const items = envQuery.data?.items ?? [];

  const handleRegister = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!envId.trim() || !description.trim() || submitting) return;
    const supportScope = scopeText
      .split(",")
      .map(s => s.trim())
      .filter(Boolean);
    const outcome = await registerAction.run(
      `/api/projects/${encodeURIComponent(projectId)}/verification-environments`,
      {
        environment_id: envId.trim(),
        revision: revision.trim() || "r1",
        description: description.trim(),
        support_scope: supportScope.length > 0 ? supportScope : ["reference_http"],
      },
      "POST",
      { actionKey: "register", lockKey: registerLockKey },
    );
    if (outcome.ok) envQuery.reload();
  };

  return (
    <details
      className="ch-disclosure"
      open={open}
      onToggle={e => setOpen(e.currentTarget.open)}
    >
      <summary>
        <span>
          验收环境配置（高级）
          {items.length > 0 ? ` · 已登记 ${items.length} 个` : ""}
        </span>
        <IconChevronDown size={14} />
      </summary>

      <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
          <span className="ch-muted" style={{ fontSize: 12 }}>
            项目级共享配置，用于登记正式验收执行环境，一般仅在项目初始化或调整验收环境时修改。
          </span>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={envQuery.loading || envQuery.refreshing}
            onClick={envQuery.reload}
          >
            <IconRefresh size={11} />
            <span>{envQuery.loading || envQuery.refreshing ? "刷新中…" : "刷新列表"}</span>
          </button>
        </div>

        {envQuery.error && <ErrorNotice code={envQuery.error} prefix="读取验收环境列表失败" />}
        {envQuery.refreshError && (
          <ErrorNotice
            tone="warn"
            code={envQuery.refreshError}
            prefix="刷新验收环境列表失败"
            action={(
              <button type="button" className="ch-btn ch-btn-sm" onClick={envQuery.reload}>
                重试
              </button>
            )}
          />
        )}

        {items.length > 0 ? (
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {items.map(item => {
              const key = `${item.reference.object_id}:${item.reference.revision}`;
              return (
                <div
                  className="ch-card-subtle"
                  key={key}
                  style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}
                >
                  <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <IdChip value={item.reference.object_id} label="环境" />
                      <span className="ch-code-tag">版本 {item.reference.revision}</span>
                      {item.support_scope.map(s => (
                        <span className="ch-code-tag" key={s}>{SCOPE_LABELS[s] ?? s}</span>
                      ))}
                    </div>
                    <span className="ch-muted" style={{ fontSize: 12 }}>
                      {item.description} · 登记于 <TimeText value={item.observed_at_utc} />
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        ) : !envQuery.loading && !envQuery.error && (
          <p className="ch-muted" style={{ margin: 0, fontSize: 12 }}>当前项目尚未登记验收环境。</p>
        )}

        <form
          className="ch-card-subtle"
          style={{ display: "flex", flexDirection: "column", gap: 10 }}
          onSubmit={e => void handleRegister(e)}
        >
          <strong style={{ fontSize: 12 }}>登记新验收环境</strong>
          <div className="ch-form-row-3">
            <label className="ch-field">
              <span className="ch-field-label">环境名称 / ID</span>
              <input
                className="ch-input ch-input-mono"
                value={envId}
                onChange={e => setEnvId(e.target.value)}
                required
                maxLength={120}
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">配置版本</span>
              <input
                className="ch-input ch-input-mono"
                value={revision}
                onChange={e => setRevision(e.target.value)}
                required
                maxLength={64}
              />
            </label>
            <label className="ch-field">
              <span className="ch-field-label">支持范围（逗号分隔）</span>
              <input
                className="ch-input ch-input-mono"
                value={scopeText}
                onChange={e => setScopeText(e.target.value)}
                required
              />
            </label>
          </div>
          <label className="ch-field">
            <span className="ch-field-label">环境说明</span>
            <input
              className="ch-input"
              value={description}
              onChange={e => setDescription(e.target.value)}
              required
              maxLength={400}
            />
          </label>
          {registerAction.error && <ErrorNotice code={registerAction.error} prefix="登记验收环境失败" />}
          <div style={{ display: "flex", justifyContent: "flex-end" }}>
            <ActionButton
              type="submit"
              size="sm"
              variant="primary"
              disabled={submitting || !canRegister}
              disabledReason={hub.whyCannot("fact.archive", registerLockKey)}
            >
              <IconPlus size={12} />
              <span>{submitting ? "登记中…" : "登记验收环境"}</span>
            </ActionButton>
          </div>
        </form>
      </div>
    </details>
  );
}
