import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { IconClose, IconPlus, IconRefresh, IconUsers } from "./components/Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, StatusBadge } from "./components/Primitives";
import { ACTION_META, ROLE_LABELS } from "./lib/status";
import { useCommandAction } from "./lib/useCommandAction";
import { useUxMode } from "./lib/uxMode";
import { preferredScrollBehavior } from "./lib/windowTheme";
import type { MemberRole, PendingCommand, RoleBindingPage, RoleBindingView } from "./types";
import type { CommandOutcome, Hub } from "./useHub";
import "./styles/ops-settings.css";

const ROLE_DEFAULT_ACTIONS: Record<MemberRole, string[]> = {
  developer: [
    "resource.read", "task.command", "task.cancel", "operation.request",
    "operation.query", "operation.stop", "operation.reconcile", "fact.archive",
    "workspace.write", "candidate.submit",
  ],
  reviewer: ["resource.read", "review.submit"],
  tester: ["human_test.enter", "human_test.pass", "human_test.request_changes", "human_test.skip"],
  deployment_approver: [
    "resource.read", "deployment.approve",
    "incident.respond", "incident.request", "incident.approve",
    "maintenance.request", "maintenance.approve",
  ],
};

const ROLE_PAGE_LIMIT = 50;

interface GroupedMember {
  userId: string;
  displayName: string | null;
  bindings: RoleBindingView[];
  mergedActions: string[];
}

function formatMemberLabel(userId: string, displayName?: string | null): string {
  const name = displayName?.trim();
  return name && name !== userId ? `${name} (${userId})` : userId;
}

function groupMembers(bindings: RoleBindingView[], currentUserId: string | null): GroupedMember[] {
  const byUser = new Map<string, GroupedMember>();
  for (const binding of bindings) {
    let group = byUser.get(binding.user_id);
    if (!group) {
      group = {
        userId: binding.user_id,
        displayName: binding.display_name?.trim() || null,
        bindings: [],
        mergedActions: [],
      };
      byUser.set(binding.user_id, group);
    } else if (!group.displayName && binding.display_name?.trim()) {
      group.displayName = binding.display_name.trim();
    }
    group.bindings.push(binding);
  }
  const result = Array.from(byUser.values()).map(group => {
    const actionSet = new Set<string>();
    for (const b of group.bindings) {
      for (const act of b.actions) actionSet.add(act);
    }
    return { ...group, mergedActions: Array.from(actionSet) };
  });
  result.sort((a, b) => {
    if (a.userId === currentUserId) return -1;
    if (b.userId === currentUserId) return 1;
    return (a.displayName ?? a.userId).localeCompare(b.displayName ?? b.userId, "zh-CN");
  });
  return result;
}

export function ProjectMembersPanel({ hub }: { hub: Hub }) {
  const { isExpert } = useUxMode();
  const project = hub.project;
  const [items, setItems] = useState<RoleBindingView[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState("");
  const [userId, setUserId] = useState("");
  const [role, setRole] = useState<MemberRole>("developer");
  const [selectedActions, setSelectedActions] = useState<string[]>(() => [...ROLE_DEFAULT_ACTIONS.developer]);
  const [revokingTarget, setRevokingTarget] = useState<RoleBindingView | null>(null);
  const requestEpoch = useRef(0);
  const grantFormRef = useRef<HTMLFormElement>(null);

  const grantAction = useCommandAction(hub);
  const revokeAction = useCommandAction(hub);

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
    setRevokingTarget(null);
    setUserId("");
    grantAction.clearError();
    revokeAction.clearError();
  }, [project?.project_id, hub.generation]);

  useEffect(() => {
    if (project?.project_id) loadRoles();
    return () => { ++requestEpoch.current; };
  }, [project?.project_id, project?.permission_revision, hub.generation]);

  const currentUserId = hub.identity?.user_id ?? null;
  const activeItems = useMemo(() => items.filter(b => !b.revoked), [items]);
  const revokedItems = useMemo(() => items.filter(b => b.revoked), [items]);
  const groupedMembers = useMemo(() => groupMembers(activeItems, currentUserId), [activeItems, currentUserId]);

  const knownMembers = useMemo(() => {
    const map = new Map<string, { user_id: string; display_name: string | null }>();
    for (const item of items) {
      const prev = map.get(item.user_id);
      if (!prev || (!prev.display_name && item.display_name)) {
        map.set(item.user_id, { user_id: item.user_id, display_name: item.display_name ?? null });
      }
    }
    return Array.from(map.values());
  }, [items]);

  if (!project) return null;

  const grantLockKey = `project:${project.project_id}:role-grant`;
  const granting = grantAction.isRunning("grant");
  const canGrant = hub.can("project.manage", grantLockKey);
  const grantDisabledReason = hub.whyCannot("project.manage", grantLockKey);
  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");

  const defaults = ROLE_DEFAULT_ACTIONS[role];
  const allowedActions = role === "deployment_approver" ? [...defaults, "actions.dispatch"] : defaults;

  const activePending = (pending: PendingCommand | null) =>
    pending && hub.pending.some(p => p.idempotency_key === pending.idempotency_key) ? pending : null;

  const grantPending = activePending(grantAction.pendingConflict);
  const revokePending = activePending(revokeAction.pendingConflict);

  const handleRoleChange = (nextRole: MemberRole) => {
    setRole(nextRole);
    setSelectedActions([...ROLE_DEFAULT_ACTIONS[nextRole]]);
  };

  const toggleAction = (action: string) => {
    setSelectedActions(prev => (prev.includes(action) ? prev.filter(item => item !== action) : [...prev, action]));
  };

  const handleGrant = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canGrant || granting || !userId.trim() || selectedActions.length === 0) return;
    const outcome = await grantAction.run(
      `/api/projects/${encodeURIComponent(project.project_id)}/role-bindings`,
      {
        expected_project_revision: project.revision,
        expected_permission_revision: project.permission_revision,
        user_id: userId.trim(),
        role,
        actions: selectedActions,
      },
      "POST",
      { actionKey: "grant", lockKey: grantLockKey },
    );
    if (outcome.ok) {
      setUserId("");
      loadRoles();
    }
  };

  const handleRevoke = async (binding: RoleBindingView): Promise<CommandOutcome> => {
    const lockKey = `project:${project.project_id}:role-revoke:${binding.binding_id}`;
    const outcome = await revokeAction.run(
      `/api/projects/${encodeURIComponent(project.project_id)}/role-bindings/revoke`,
      {
        expected_project_revision: project.revision,
        expected_permission_revision: project.permission_revision,
        binding_id: binding.binding_id,
      },
      "POST",
      { actionKey: `revoke:${binding.binding_id}`, lockKey },
    );
    if (outcome.ok) loadRoles();
    return outcome;
  };

  const revokingActiveTarget = revokingTarget ? revokeAction.isRunning(`revoke:${revokingTarget.binding_id}`) : false;
  const currentUserInKnown = currentUserId ? knownMembers.some(m => m.user_id === currentUserId) : false;

  const focusGrantForMember = (targetUserId: string) => {
    setUserId(targetUserId);
    grantFormRef.current?.scrollIntoView({ behavior: preferredScrollBehavior(), block: "nearest" });
  };

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head">
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>项目成员与角色权限</h1>
          <p className="ch-muted">
            项目 {project.name}{isExpert ? ` · 修订 r${project.revision}` : ""}
          </p>
        </div>
        <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={loadRoles}>
          <IconRefresh size={13} />
          <span>{loading ? "查询中…" : "刷新列表"}</span>
        </button>
      </div>

      {!hub.availableActions.includes("project.manage") && (
        <Callout tone="info">当前账号没有项目管理权限，仅可查看已有角色绑定；需要项目所有者执行授权与撤销。</Callout>
      )}

      {/* 已聚合的成员卡片列表 */}
      <section className="ch-section">
        <div className="ch-section-head">
          <h2 className="ch-section-title">
            <IconUsers size={15} />
            <span>项目成员 ({groupedMembers.length} 人 · {activeItems.length}{nextCursor ? "+" : ""} 条角色绑定)</span>
          </h2>
          {revokedItems.length > 0 && <span className="ch-muted">另有 {revokedItems.length} 条已撤销记录</span>}
        </div>

        {error && <ErrorNotice code={error} prefix="读取角色绑定失败" />}

        {groupedMembers.length === 0 && revokedItems.length === 0 && !loading ? (
          <EmptyState
            icon={<IconUsers size={18} />}
            title="暂无角色绑定"
            description="项目所有者默认持有项目管理权限；如需执行工作区写入、构建、审查或人工测试，请在下方为对应账号授予角色。"
          />
        ) : (
          <div className="ch-stack-sm">
            {groupedMembers.map(member => {
              const hasDisplayName = Boolean(member.displayName && member.displayName !== member.userId);
              const avatarChar = (member.displayName?.[0] ?? member.userId[0] ?? "成").toUpperCase();
              const isSelf = member.userId === currentUserId;
              return (
                <article className="ch-member-card" key={member.userId}>
                  <div className="ch-member-card-head">
                    <div className="ch-member-card-identity">
                      <span className="ch-user-avatar" aria-hidden="true">{avatarChar}</span>
                      <div className="ch-stack-xs" style={{ gap: 2, minWidth: 0 }}>
                        <div className="ch-row ch-row-wrap" style={{ gap: 6 }}>
                          <strong>{hasDisplayName ? member.displayName : member.userId}</strong>
                          {hasDisplayName && <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>({member.userId})</span>}
                          {isSelf && <span className="ch-code-tag">当前账号</span>}
                        </div>
                        <div className="ch-member-card-meta">
                          <span>持有 {member.bindings.length} 个角色</span>
                          <span>·</span>
                          <span>合并共 {member.mergedActions.length} 项生效权限</span>
                        </div>
                      </div>
                    </div>

                    {canManage && (
                      <button
                        type="button"
                        className="ch-btn ch-btn-xs"
                        onClick={() => focusGrantForMember(member.userId)}
                      >
                        <IconPlus size={11} />
                        <span>追加角色</span>
                      </button>
                    )}
                  </div>

                  {/* 角色徽章与独立撤销入口 */}
                  <div className="ch-row ch-row-wrap" style={{ gap: 8 }}>
                    <span className="ch-muted" style={{ fontSize: 12 }}>已授予角色：</span>
                    {member.bindings.map(binding => {
                      const revokingThis = revokeAction.isRunning(`revoke:${binding.binding_id}`);
                      const roleLabel = ROLE_LABELS[binding.role] ?? binding.role;
                      return (
                        <span
                          key={binding.binding_id}
                          className="ch-id-chip"
                          style={{ paddingRight: 4, gap: 6 }}
                          title={`角色：${roleLabel}（包含 ${binding.actions.length} 项权限）`}
                        >
                          <span style={{ fontWeight: 600, color: "var(--text-primary)" }}>{roleLabel}</span>
                          {isExpert && <span className="ch-mono" style={{ fontSize: 11, opacity: 0.7 }}>{binding.binding_id.slice(0, 8)}</span>}
                          <ActionButton
                            size="sm"
                            variant="ghost"
                            className="ch-btn-xs"
                            disabled={revokingThis || !canManage}
                            disabledReason={manageDisabledReason}
                            onClick={() => { revokeAction.clearError(); setRevokingTarget(binding); }}
                            title={`撤销「${roleLabel}」角色`}
                            aria-label={`撤销 ${formatMemberLabel(member.userId, member.displayName)} 的${roleLabel}角色`}
                          >
                            <IconClose size={11} />
                            <span>{revokingThis ? "撤销中" : "撤销"}</span>
                          </ActionButton>
                        </span>
                      );
                    })}
                  </div>

                  {/* 去重合并后的总权限摘要 */}
                  <div className="ch-row ch-row-wrap" style={{ gap: 6 }}>
                    {member.mergedActions.map(act => (
                      <span className="ch-code-tag" key={act} title={isExpert ? `${ACTION_META[act]?.label ?? act} (${act})` : ACTION_META[act]?.label ?? act}>
                        {ACTION_META[act]?.label ?? act}
                      </span>
                    ))}
                  </div>
                </article>
              );
            })}

            {revokedItems.length > 0 && (
              <details className="ch-disclosure">
                <summary><span>查看已撤销的历史记录（{revokedItems.length}）</span></summary>
                <div className="ch-disclosure-body ch-stack-sm">
                  {revokedItems.map(binding => {
                    const hasDisplayName = Boolean(binding.display_name?.trim() && binding.display_name.trim() !== binding.user_id);
                    return (
                      <div className="ch-card-subtle" key={binding.binding_id} style={{ opacity: 0.72 }}>
                        <div className="ch-row ch-row-wrap">
                          <strong>{hasDisplayName ? binding.display_name : binding.user_id}</strong>
                          {hasDisplayName && <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>({binding.user_id})</span>}
                          <span className="ch-code-tag">{ROLE_LABELS[binding.role] ?? binding.role}</span>
                          <StatusBadge value="disabled" label="已撤销" />
                          {isExpert && <IdChip value={binding.binding_id} label="绑定 ID" />}
                        </div>
                        <div className="ch-row ch-row-wrap" style={{ gap: 6 }}>
                          {binding.actions.map(act => (
                            <span className="ch-code-tag" key={act} title={act}>{ACTION_META[act]?.label ?? act}</span>
                          ))}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </details>
            )}

            {nextCursor && (
              <div style={{ display: "flex", justifyContent: "center", paddingTop: 4 }}>
                <button type="button" className="ch-btn ch-btn-sm" disabled={loading || loadingMore} onClick={loadMoreRoles}>
                  {loadingMore ? "正在加载更多…" : "加载更多成员"}
                </button>
              </div>
            )}
          </div>
        )}
      </section>

      {/* 授予新角色表单 */}
      <form ref={grantFormRef} className="ch-card" onSubmit={handleGrant}>
        <div className="ch-section-head">
          <h2 className="ch-section-title">
            <IconPlus size={14} />
            <span>授予成员角色与权限</span>
          </h2>
          {hub.identity && !currentUserInKnown && (
            <button type="button" className="ch-preset-btn" onClick={() => setUserId(hub.identity!.user_id)}>
              选择当前账号（{hub.identity.display_name || hub.identity.user_id}）
            </button>
          )}
        </div>

        {knownMembers.length > 0 && (
          <div className="ch-field">
            <span className="ch-field-label">快捷选择已有成员（也可直接在下方输入新成员用户 ID）</span>
            <div className="ch-member-chips">
              {knownMembers.map(member => {
                const isSelf = member.user_id === currentUserId;
                const active = userId.trim() === member.user_id;
                return (
                  <button
                    key={member.user_id}
                    type="button"
                    className={`ch-preset-btn${active ? " active" : ""}`}
                    title={`用户 ID：${member.user_id}`}
                    onClick={() => setUserId(member.user_id)}
                  >
                    {member.display_name || member.user_id}
                    {isSelf ? "（当前账号）" : ""}
                  </button>
                );
              })}
            </div>
          </div>
        )}

        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">目标用户 ID</span>
            <input
              className="ch-input ch-input-mono"
              value={userId}
              onChange={e => setUserId(e.target.value)}
              required
              maxLength={128}
              placeholder="输入用户 ID，或点击上方已有成员快捷填入"
            />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">角色</span>
            <select className="ch-select" value={role} onChange={e => handleRoleChange(e.target.value as MemberRole)}>
              {(["developer", "reviewer", "tester", "deployment_approver"] as const).map(r => (
                <option key={r} value={r}>{ROLE_LABELS[r] ?? r}</option>
              ))}
            </select>
          </label>
        </div>

        <div className="ch-field">
          <div className="ch-field-label">
            <span>授予权限项（已限定在该角色允许的范围内，当前选中 {selectedActions.length} 项）</span>
            <button type="button" className="ch-preset-btn" onClick={() => setSelectedActions([...defaults])}>
              全选该角色推荐权限
            </button>
          </div>
          {role === "deployment_approver" && (
            <p className="ch-field-hint">触发 GitHub Actions 需单独勾选；使用该功能的成员还需有读取项目资源的权限。</p>
          )}
          <div className="ch-perm-grid">
            {allowedActions.map(action => {
              const checked = selectedActions.includes(action);
              const label = ACTION_META[action]?.label ?? action;
              return (
                <label className="ch-perm-item" key={action} title={`${label} (${action})`} style={{ cursor: "pointer", flexDirection: "row", alignItems: "center", gap: 8 }}>
                  <input type="checkbox" checked={checked} onChange={() => toggleAction(action)} />
                  <span className="ch-perm-name">{label}</span>
                </label>
              );
            })}
          </div>
        </div>

        {grantAction.error && (
          <ErrorNotice
            code={grantAction.error}
            prefix="授予角色绑定失败"
            action={grantPending ? (
              <ActionButton
                size="sm"
                disabled={!hub.connectedLive || hub.isBusy(`retry:${grantPending.idempotency_key}`)}
                disabledReason={hub.whyCannot(undefined, `retry:${grantPending.idempotency_key}`)}
                onClick={() => {
                  void hub.retry(grantPending).then(res => {
                    if (res.ok) { grantAction.clearError(); loadRoles(); }
                    else if (res.error) grantAction.setError(res.error);
                  });
                }}
              >
                {hub.isBusy(`retry:${grantPending.idempotency_key}`) ? "正在核对…" : "核对结果"}
              </ActionButton>
            ) : undefined}
          />
        )}

        <div className="ch-row-end">
          <ActionButton
            type="submit"
            variant="primary"
            disabled={granting || !canGrant || !userId.trim() || selectedActions.length === 0}
            disabledReason={
              grantDisabledReason
              ?? (!userId.trim() ? "请先选择成员或填写目标用户 ID" : undefined)
              ?? (selectedActions.length === 0 ? "请至少勾选一项授予权限" : undefined)
            }
          >
            {granting ? "正在提交授权…" : "授予角色绑定"}
          </ActionButton>
        </div>
      </form>

      <ConfirmDialog
        open={Boolean(revokingTarget)}
        title="确认撤销该成员角色绑定？"
        confirmLabel="确认撤销"
        busy={revokingActiveTarget}
        description={
          revokingTarget ? (
            <div className="ch-form-stack">
              <p style={{ margin: 0 }}>
                即将撤销成员 <strong>{formatMemberLabel(revokingTarget.user_id, revokingTarget.display_name)}</strong> 的「{ROLE_LABELS[revokingTarget.role] ?? revokingTarget.role}」角色绑定，对应权限将立即失效。
              </p>
              {revokeAction.error && (
                <ErrorNotice
                  code={revokeAction.error}
                  prefix="撤销角色绑定失败"
                  action={revokePending ? (
                    <ActionButton
                      size="sm"
                      disabled={!hub.connectedLive || hub.isBusy(`retry:${revokePending.idempotency_key}`)}
                      disabledReason={hub.whyCannot(undefined, `retry:${revokePending.idempotency_key}`)}
                      onClick={() => {
                        void hub.retry(revokePending).then(res => {
                          if (res.ok) { revokeAction.clearError(); setRevokingTarget(null); loadRoles(); }
                          else if (res.error) revokeAction.setError(res.error);
                        });
                      }}
                    >
                      {hub.isBusy(`retry:${revokePending.idempotency_key}`) ? "正在核对…" : "核对结果"}
                    </ActionButton>
                  ) : undefined}
                />
              )}
            </div>
          ) : null
        }
        onCancel={() => { if (!revokingActiveTarget) { revokeAction.clearError(); setRevokingTarget(null); } }}
        onConfirm={() => {
          if (!revokingTarget || revokingActiveTarget) return;
          void handleRevoke(revokingTarget).then(outcome => {
            if (outcome.ok) setRevokingTarget(null);
          });
        }}
      />
    </div>
  );
}
