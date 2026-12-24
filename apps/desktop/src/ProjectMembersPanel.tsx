import { useEffect, useRef, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { IconPlus, IconRefresh, IconUsers } from "./components/Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, StatusBadge } from "./components/Primitives";
import { ACTION_META, ROLE_LABELS } from "./lib/status";
import type { MemberRole, RoleBindingPage, RoleBindingView } from "./types";
import type { Hub } from "./useHub";

const ROLE_DEFAULT_ACTIONS: Record<MemberRole, string[]> = {
  developer: [
    "resource.read", "task.command", "task.cancel", "operation.request",
    "operation.query", "operation.stop", "operation.reconcile", "fact.archive",
    "workspace.write", "candidate.submit",
  ],
  reviewer: ["resource.read", "review.submit"],
  tester: ["human_test.enter", "human_test.pass", "human_test.request_changes", "human_test.skip"],
  deployment_approver: ["resource.read", "deployment.approve", "incident.respond", "incident.request", "incident.approve"],
};

const ROLE_PAGE_LIMIT = 50;

export function ProjectMembersPanel({ hub }: { hub: Hub }) {
  const project = hub.snapshot?.project;
  const [items, setItems] = useState<RoleBindingView[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [userId, setUserId] = useState(hub.identity?.user_id ?? "");
  const [role, setRole] = useState<MemberRole>("developer");
  const [selectedActions, setSelectedActions] = useState<string[]>(() => [...ROLE_DEFAULT_ACTIONS.developer]);
  const [submitting, setSubmitting] = useState(false);
  const [actionError, setActionError] = useState("");
  const [revokingTarget, setRevokingTarget] = useState<RoleBindingView | null>(null);
  const requestEpoch = useRef(0);

  const loadRoles = () => {
    if (!project || !hub.generation) return;
    const req = ++requestEpoch.current;
    setLoading(true);
    setLoadingMore(false);
    setError("");
    void hub.query<RoleBindingPage>(
      `/api/projects/${encodeURIComponent(project.project_id)}/role-bindings?limit=${ROLE_PAGE_LIMIT}`,
    ).then(
      page => {
        if (requestEpoch.current !== req) return;
        setItems(page.items);
        setNextCursor(page.next_cursor);
        setLoading(false);
      },
      reason => {
        if (requestEpoch.current !== req) return;
        setLoading(false);
        if (!sessionChanged(reason)) setError(codeOf(reason));
      },
    );
  };

  const loadMoreRoles = () => {
    if (!project || !hub.generation || !nextCursor || loading || loadingMore) return;
    const req = requestEpoch.current;
    const cursor = nextCursor;
    setLoadingMore(true);
    setError("");
    void hub.query<RoleBindingPage>(
      `/api/projects/${encodeURIComponent(project.project_id)}/role-bindings?after=${encodeURIComponent(cursor)}&limit=${ROLE_PAGE_LIMIT}`,
    ).then(
      page => {
        if (requestEpoch.current !== req) return;
        setItems(previous => {
          const seen = new Set(previous.map(item => item.binding_id));
          return [...previous, ...page.items.filter(item => !seen.has(item.binding_id))];
        });
        setNextCursor(page.next_cursor);
        setLoadingMore(false);
      },
      reason => {
        if (requestEpoch.current !== req) return;
        setLoadingMore(false);
        if (!sessionChanged(reason)) setError(codeOf(reason));
      },
    );
  };

  useEffect(() => {
    setItems([]);
    setNextCursor(null);
    if (project?.project_id) loadRoles();
    return () => { ++requestEpoch.current; };
  }, [project?.project_id, project?.permission_revision, hub.generation]);

  if (!project) return null;

  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");
  const defaults = ROLE_DEFAULT_ACTIONS[role];
  const allowedActions = role === "deployment_approver" ? [...defaults, "actions.dispatch"] : defaults;

  const handleRoleChange = (nextRole: MemberRole) => {
    setRole(nextRole);
    setSelectedActions([...ROLE_DEFAULT_ACTIONS[nextRole]]);
  };

  const toggleAction = (action: string) => {
    setSelectedActions(prev =>
      prev.includes(action) ? prev.filter(item => item !== action) : [...prev, action],
    );
  };

  const handleGrant = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canManage || !userId.trim() || selectedActions.length === 0) return;
    setActionError("");
    setSubmitting(true);
    const outcome = await hub.command(`/api/projects/${encodeURIComponent(project.project_id)}/role-bindings`, {
      expected_project_revision: project.revision,
      expected_permission_revision: project.permission_revision,
      user_id: userId.trim(),
      role,
      actions: selectedActions,
    });
    setSubmitting(false);
    if (outcome.ok) loadRoles();
    else if (outcome.error) setActionError(outcome.error);
  };

  const handleRevoke = async (binding: RoleBindingView) => {
    if (!canManage) return;
    setActionError("");
    setSubmitting(true);
    const outcome = await hub.command(`/api/projects/${encodeURIComponent(project.project_id)}/role-bindings/revoke`, {
      expected_project_revision: project.revision,
      expected_permission_revision: project.permission_revision,
      binding_id: binding.binding_id,
    });
    setSubmitting(false);
    if (outcome.ok) loadRoles();
    else if (outcome.error) setActionError(outcome.error);
  };

  const activeItems = items.filter(b => !b.revoked);
  const revokedItems = items.filter(b => b.revoked);

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head">
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>项目成员与角色权限</h1>
          <p className="ch-muted">
            项目 {project.name} · 修订 r{project.revision}
          </p>
        </div>
        <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={loadRoles}>
          <IconRefresh size={13} />
          <span>{loading ? "查询中…" : "刷新列表"}</span>
        </button>
      </div>

      {!hub.snapshot?.available_actions.includes("project.manage") && (
        <Callout tone="info">当前账号没有项目管理权限，仅可查看已有角色绑定；需要项目创建者执行授权与撤销。</Callout>
      )}

      <form className="ch-card" onSubmit={handleGrant}>
        <div className="ch-section-head">
          <h2 className="ch-section-title">
            <IconPlus size={14} />
            <span>授予成员角色与动作</span>
          </h2>
          {hub.identity && (
            <button
              type="button"
              className="ch-preset-btn"
              onClick={() => setUserId(hub.identity!.user_id)}
            >
              填入当前登录人 ({hub.identity.user_id})
            </button>
          )}
        </div>

        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">目标用户 ID</span>
            <input
              className="ch-input ch-input-mono"
              value={userId}
              onChange={e => setUserId(e.target.value)}
              required
              maxLength={128}
              placeholder="例如 owner / demo-owner / dev-alice"
            />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">角色</span>
            <select
              className="ch-select"
              value={role}
              onChange={e => handleRoleChange(e.target.value as MemberRole)}
            >
              {(["developer", "reviewer", "tester", "deployment_approver"] as const).map(r => (
                <option key={r} value={r}>{ROLE_LABELS[r] ?? r}</option>
              ))}
            </select>
          </label>
        </div>

        <div className="ch-field">
          <div className="ch-field-label">
            <span>授予动作清单（已限定在该角色允许的范围内，当前选中 {selectedActions.length} 项）</span>
            <button type="button" className="ch-preset-btn" onClick={() => setSelectedActions([...defaults])}>
              全选该角色推荐动作
            </button>
          </div>
          {role === "deployment_approver" && <p className="ch-field-hint">
            触发 GitHub Actions 需单独勾选。使用该功能的成员还需有读取项目资源的权限。
          </p>}
          <div className="ch-perm-grid">
            {allowedActions.map(action => {
              const checked = selectedActions.includes(action);
              return (
                <label className="ch-perm-item" key={action} style={{ cursor: "pointer", flexDirection: "row", alignItems: "center", gap: 8 }}>
                  <input type="checkbox" checked={checked} onChange={() => toggleAction(action)} />
                  <div style={{ display: "flex", flexDirection: "column", minWidth: 0 }}>
                    <span className="ch-perm-name">{ACTION_META[action]?.label ?? action}</span>
                    <span className="ch-perm-code">{action}</span>
                  </div>
                </label>
              );
            })}
          </div>
        </div>

        {actionError && <ErrorNotice code={actionError} prefix="角色权限变更失败" />}

        <div style={{ display: "flex", justifyContent: "flex-end" }}>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={submitting || !canManage || !userId.trim() || selectedActions.length === 0}
            disabledReason={manageDisabledReason ?? (selectedActions.length === 0 ? "请至少勾选一项授予动作" : undefined)}
          >
            {submitting ? "正在提交授权…" : "授予角色绑定"}
          </ActionButton>
        </div>
      </form>

      {error && <ErrorNotice code={error} prefix="读取角色绑定失败" />}

      <section className="ch-section">
        <div className="ch-section-head">
          <h2 className="ch-section-title">
            <IconUsers size={15} />
            <span>有效角色绑定 ({activeItems.length}{nextCursor ? "+" : ""})</span>
          </h2>
          {revokedItems.length > 0 && <span className="ch-muted">另有 {revokedItems.length} 条已撤销记录</span>}
        </div>

        {activeItems.length === 0 && revokedItems.length === 0 && !loading ? (
          <EmptyState
            icon={<IconUsers size={18} />}
            title="暂无角色绑定"
            description="项目 Owner 默认持有项目管理权限；如需亲自执行工作区写入、构建、审查或人工测试，请在上方为自己授予对应角色。"
          />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {activeItems.map(binding => (
              <div className="ch-card" key={binding.binding_id}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <strong className="ch-mono">{binding.user_id}</strong>
                    <span className="ch-code-tag">{ROLE_LABELS[binding.role] ?? binding.role}</span>
                    <StatusBadge value="active" label="生效中" />
                    <IdChip value={binding.binding_id} label="绑定" />
                    <span className="ch-muted ch-mono">r{binding.revision}</span>
                  </div>
                  <ActionButton
                    size="sm"
                    variant="danger"
                    disabled={submitting || !canManage}
                    disabledReason={manageDisabledReason}
                    onClick={() => setRevokingTarget(binding)}
                  >
                    撤销绑定
                  </ActionButton>
                </div>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                  {binding.actions.map(act => (
                    <span className="ch-code-tag" key={act} title={act}>{ACTION_META[act]?.label ?? act}</span>
                  ))}
                </div>
              </div>
            ))}
            {revokedItems.length > 0 && (
              <details className="ch-disclosure">
                <summary>
                  <span>查看已撤销的历史记录（{revokedItems.length}）</span>
                </summary>
                <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {revokedItems.map(binding => (
                    <div className="ch-card-subtle" key={binding.binding_id} style={{ opacity: 0.72 }}>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <strong className="ch-mono">{binding.user_id}</strong>
                        <span className="ch-code-tag">{ROLE_LABELS[binding.role] ?? binding.role}</span>
                        <StatusBadge value="disabled" label="已撤销" />
                        <IdChip value={binding.binding_id} label="绑定" />
                      </div>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {binding.actions.map(act => (
                          <span className="ch-code-tag" key={act} title={act}>{ACTION_META[act]?.label ?? act}</span>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </details>
            )}
            {nextCursor && (
              <div style={{ display: "flex", justifyContent: "center", paddingTop: 4 }}>
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  disabled={loading || loadingMore}
                  onClick={loadMoreRoles}
                >
                  {loadingMore ? "正在加载更多…" : "加载更多成员"}
                </button>
              </div>
            )}
          </div>
        )}
      </section>

      <ConfirmDialog
        open={Boolean(revokingTarget)}
        title="确认撤销该成员角色绑定？"
        confirmLabel="确认撤销"
        busy={submitting}
        description={
          revokingTarget ? (
            <p style={{ margin: 0 }}>
              即将撤销用户 <strong className="ch-mono">{revokingTarget.user_id}</strong> 的「{ROLE_LABELS[revokingTarget.role] ?? revokingTarget.role}」角色绑定，对应权限将立即失效。
            </p>
          ) : null
        }
        onCancel={() => { if (!submitting) setRevokingTarget(null); }}
        onConfirm={() => {
          const target = revokingTarget;
          setRevokingTarget(null);
          if (target) void handleRevoke(target);
        }}
      />
    </div>
  );
}
