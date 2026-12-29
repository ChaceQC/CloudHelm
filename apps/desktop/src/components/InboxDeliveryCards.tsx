import { useEffect, useRef, useState } from "react";
import type { AgentSummary } from "../hub-contract.generated";
import { objectPath, taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { useScopedQuery } from "../lib/useScopedQuery";
import { useUxMode } from "../lib/uxMode";
import type { EnvironmentView, InboxConfigNeeded, InboxPendingApproval } from "../types";
import type { Hub } from "../useHub";
import { ApproveDeploymentModal } from "./ApproveDeploymentModal";
import { IconCheckCircle, IconChevronDown, IconCode } from "./Icons";
import { MissingConfigForm } from "./MissingConfigForm";
import { ActionButton, IdChip, StatusBadge, TimeText } from "./Primitives";

const CHECK_LABELS: Record<string, string> = {
  https: "HTTPS 服务",
  archive: "制品归档",
  resources: "资源配额",
  configuration: "运行配置",
  callback: "节点回连",
  plan: "计划与环境",
};

export function ApprovalDiffButton({
  hub, nav, taskId, title, variant = "default", className,
}: {
  hub: Hub;
  nav: AppNavigation;
  taskId?: string | null;
  title?: string;
  variant?: "default" | "ghost";
  className?: string;
}) {
  const [resolving, setResolving] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const mountedRef = useRef(true);
  useEffect(() => {
    mountedRef.current = true;
    return () => { mountedRef.current = false; };
  }, []);

  useEffect(() => { setUnavailable(false); }, [taskId]);

  if (!taskId) return null;

  const canRead = hub.availableActions.includes("operation.query")
    && hub.availableActions.includes("resource.read");
  const reason = !canRead ? "当前账号没有查看代码差异的权限" : !hub.generation ? "尚未连接到 Hub" : undefined;

  const handleOpenDiff = async () => {
    if (reason || resolving) return;
    const drawerTitle = title ?? "代码差异";
    setResolving(true);
    let targetWorkItemId: string | undefined;
    try {
      const summary = await hub.query<AgentSummary>(`${taskPath(taskId)}/agent-summary`, () => mountedRef.current);
      const materialized = summary.work_items.filter(item => Boolean(item.materialization_operation_id));
      targetWorkItemId = materialized[0]?.work_item_id
        ?? summary.work_items.find(item => item.state === "accepted" || item.state === "submitted")?.work_item_id
        ?? summary.work_items[0]?.work_item_id;
    } catch {
      targetWorkItemId = undefined;
    } finally {
      if (mountedRef.current) setResolving(false);
    }

    if (!mountedRef.current) return;
    if (targetWorkItemId) {
      nav.openDrawer({ kind: "diff", taskId, workItemId: targetWorkItemId, title: drawerTitle });
    } else {
      setUnavailable(true);
    }
  };

  const disabledReason = reason ?? (unavailable ? "该任务暂无可对比的工作区改动" : undefined);

  return (
    <ActionButton size="sm" variant={variant} className={className} disabled={!!disabledReason || resolving} disabledReason={disabledReason} onClick={() => { void handleOpenDiff(); }}>
      <IconCode size={12} />
      <span>{resolving ? "读取差异…" : unavailable ? "暂无差异" : "代码差异"}</span>
    </ActionButton>
  );
}

export function ApprovalChangeDetails({
  item, defaultOpen = false,
}: {
  item: InboxPendingApproval;
  defaultOpen?: boolean;
}) {
  const goal = item.task_goal_summary?.trim() ?? "";
  const showGoal = goal.length > 0 && goal !== (item.task_title ?? "").trim();
  const highlights = item.change_highlights ?? [];
  const paths = item.changed_paths ?? [];
  const nodeBuild = item.readiness?.checks.some(check => check.code === "deployment_node_archive_registered");

  if (!nodeBuild && !showGoal && highlights.length === 0 && paths.length === 0) return null;

  const summaryParts: string[] = [];
  if (highlights.length > 0) summaryParts.push(`${highlights.length} 条改动要点`);
  if (paths.length > 0) summaryParts.push(`${paths.length} 个改动路径`);
  const summaryTitle = summaryParts.length > 0 ? `改动明细（${summaryParts.join(" · ")}）` : "任务说明与构建方式";

  return (
    <details className="ch-disclosure ch-inbox-disclosure" open={defaultOpen}>
      <summary>
        <span>{summaryTitle}</span>
        <IconChevronDown size={13} />
      </summary>
      <div className="ch-disclosure-body ch-form-stack" style={{ gap: 8 }}>
        {nodeBuild && <div className="ch-change-goal">目标机已使用源码构建镜像，部署时会直接在本机加载。</div>}
        {showGoal && (
          <div className="ch-change-goal">
            <span className="ch-change-label">任务目标：</span>
            <span>{goal}</span>
          </div>
        )}
        {highlights.length > 0 && (
          <div className="ch-change-block">
            <span className="ch-change-label">改动要点</span>
            <ul className="ch-change-highlights">
              {highlights.map((text, idx) => <li key={`${idx}-${text.slice(0, 24)}`}>{text}</li>)}
            </ul>
          </div>
        )}
        {paths.length > 0 && (
          <div className="ch-change-block">
            <span className="ch-change-label">涉及路径（{paths.length}）</span>
            <div className="ch-path-chips">
              {paths.map(path => <span key={path} className="ch-code-inline ch-path-chip">{path}</span>)}
            </div>
          </div>
        )}
      </div>
    </details>
  );
}

export function ApprovalInboxCard({
  hub, projectId, item, nav,
}: {
  hub: Hub;
  projectId: string;
  item: InboxPendingApproval;
  nav: AppNavigation;
}) {
  const { isExpert } = useUxMode();
  const [approveOpen, setApproveOpen] = useState(false);

  const approveLockKey = `plan:${item.plan_id}:approve`;
  const failedChecks = item.readiness?.checks.filter(c => !c.passed) ?? [];
  const displayTitle = item.task_title
    || (item.source_revision_id ? `源码发布 · ${shortenId(item.source_revision_id, 10)}` : `源码发布 · ${item.source_commit.slice(0, 8)}`);
  const disabledReason = !item.can_approve
    ? "当前账号没有批准部署的权限"
    : hub.whyCannot("deployment.approve", approveLockKey);
  const tone = item.has_database_migration ? "warn" : "info";

  return (
    <article className="ch-inbox-row">
      <div className="ch-inbox-row-main">
        <div className="ch-inbox-row-body">
          <div className="ch-inbox-row-top">
            <span className={`ch-inbox-dot ${tone}`} aria-hidden="true" />
            <span className="ch-inbox-kind-pill info">待批准上线</span>
            <h3 className="ch-inbox-row-title">{displayTitle}</h3>
            <StatusBadge
              value={item.readiness_ready ? "passed" : item.readiness ? "failed" : "pending"}
              label={item.readiness_ready ? "预检通过" : item.readiness ? `${failedChecks.length} 项未过` : "待预检"}
              domain="deployment"
            />
            {item.has_database_migration && (
              <span className="ch-code-tag ch-inbox-tag-danger">
                含迁移 {item.from_database_revision ?? "空"} → {item.target_database_revision}
              </span>
            )}
          </div>

          <div className="ch-inbox-row-sub">
            <span className="ch-inbox-sub-strong">{item.environment_id}{isExpert ? ` (${item.target_id})` : ""}</span>
            {item.services && item.services.length > 0 && <span>{item.services.join("、")}</span>}
            {item.change_summary && <span className="ch-inbox-sub-desc" title={item.change_summary}>{item.change_summary}</span>}
            <span>截止 <TimeText value={item.start_before} mode="countdown" /></span>
          </div>
        </div>

        <div className="ch-inbox-row-actions">
          {item.task_id && (
            <ApprovalDiffButton hub={hub} nav={nav} taskId={item.task_id} title={`${displayTitle} · 代码差异`} variant="ghost" />
          )}
          <button type="button" className="ch-btn ch-btn-sm ch-btn-ghost" onClick={() => nav.openPlan(item.plan_id)}>
            计划
          </button>
          <ActionButton variant="primary" size="sm" disabled={!!disabledReason} disabledReason={disabledReason} onClick={() => setApproveOpen(true)}>
            <IconCheckCircle size={13} />
            <span>{item.readiness_ready ? "批准部署" : "预检并批准"}</span>
          </ActionButton>
        </div>
      </div>

      {isExpert && (
        <div className="ch-inbox-row-extra">
          <span className="ch-code-inline">{item.source_commit.slice(0, 8)}</span>
          {item.delivery_id && <IdChip value={item.delivery_id} label="交付 ID" onClick={() => nav.openDelivery(item.delivery_id!)} />}
        </div>
      )}

      <ApprovalChangeDetails item={item} />

      {item.readiness && (
        <details className="ch-disclosure ch-inbox-disclosure">
          <summary>
            <span>部署前预检（{item.readiness.checks.filter(c => c.passed).length}/{item.readiness.checks.length} 通过）</span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body ch-checklist">
            {item.readiness.checks.map((chk, idx) => (
              <div key={`${chk.kind}-${chk.role ?? idx}`} className="ch-check-row">
                <span><strong>{CHECK_LABELS[chk.kind] ?? chk.kind}</strong>{chk.role ? ` · ${chk.role}` : ""}：{chk.detail}</span>
                <StatusBadge value={chk.passed ? "passed" : "failed"} label={chk.passed ? "通过" : "未通过"} domain="deployment" />
              </div>
            ))}
          </div>
        </details>
      )}

      <ApproveDeploymentModal
        open={approveOpen}
        hub={hub}
        projectId={projectId}
        planId={item.plan_id}
        environmentLabel={item.environment_id}
        releaseLabel={`${displayTitle} · ${item.source_commit.slice(0, 8)}`}
        onApproved={() => { void hub.refreshInbox(); }}
        onClose={() => setApproveOpen(false)}
      />
    </article>
  );
}

export function ConfigNeededInboxCard({
  hub, projectId, item, nav,
}: {
  hub: Hub;
  projectId: string;
  item: InboxConfigNeeded;
  nav: AppNavigation;
}) {
  const { isExpert } = useUxMode();
  const [formOpen, setFormOpen] = useState(false);
  const environment = useScopedQuery<EnvironmentView>({
    hub,
    route: objectPath(projectId, "environments", item.binding_id),
    enabled: formOpen,
    deps: [hub.domainRevs.environmentById[item.binding_id], hub.domainRevs.environments],
  });

  const disabledReason = !item.can_manage
    ? "补充环境配置需要项目管理权限"
    : hub.whyCannot("project.manage");

  const missingParams = item.missing_parameters ?? [];
  const missingSecrets = item.missing_secret_slots ?? [];
  const missingFiles = item.missing_config_files ?? [];
  const affectedServices = [...new Set([
    ...missingParams.flatMap(slot => slot.services),
    ...missingSecrets.flatMap(slot => slot.services),
    ...missingFiles.flatMap(slot => slot.services),
  ])];

  const missingCounts: string[] = [];
  if (item.missing_resources) missingCounts.push("资源配额");
  if (missingParams.length > 0) missingCounts.push(`${missingParams.length} 项参数`);
  if (missingSecrets.length > 0) missingCounts.push(`${missingSecrets.length} 项密钥`);
  if (missingFiles.length > 0) missingCounts.push(`${missingFiles.length} 个配置文件`);

  const displayTitle = item.task_title
    || (item.source_revision_id ? `源码 ${shortenId(item.source_revision_id, 10)}` : "待配置发布");

  return (
    <article className="ch-inbox-row">
      <div className="ch-inbox-row-main">
        <div className="ch-inbox-row-body">
          <div className="ch-inbox-row-top">
            <span className="ch-inbox-dot warn" aria-hidden="true" />
            <span className="ch-inbox-kind-pill warn">需补配置</span>
            <h3 className="ch-inbox-row-title">{item.environment_id} · {displayTitle}</h3>
            {missingCounts.length > 0 && (
              <span className="ch-code-tag ch-tag-warn">缺 {missingCounts.join(" · ")}</span>
            )}
          </div>

          <div className="ch-inbox-row-sub">
            {affectedServices.length > 0 && <span className="ch-mono">{affectedServices.join("、")}</span>}
            {item.summary && <span className="ch-inbox-sub-desc" title={item.summary}>{item.summary}</span>}
          </div>
        </div>

        <div className="ch-inbox-row-actions">
          <button type="button" className="ch-btn ch-btn-sm ch-btn-ghost" onClick={() => nav.openDeploy(item.binding_id, "environments")}>
            环境
          </button>
          <button
            type="button"
            className="ch-btn ch-btn-sm ch-btn-primary"
            aria-expanded={formOpen}
            onClick={() => setFormOpen(prev => !prev)}
          >
            {formOpen ? "收起表单" : "补充配置"}
          </button>
        </div>
      </div>

      {isExpert && (
        <div className="ch-inbox-row-extra">
          <IdChip value={item.release_id} label="版本 ID" onClick={() => nav.openRelease(item.release_id)} />
          {item.delivery_id && <IdChip value={item.delivery_id} label="交付 ID" onClick={() => nav.openDelivery(item.delivery_id!)} />}
        </div>
      )}

      {formOpen && (
        <div className="ch-inbox-inline-form">
          <MissingConfigForm
            hub={hub}
            projectId={projectId}
            bindingId={item.binding_id}
            releaseId={item.release_id}
            deliveryId={item.delivery_id}
            todoId={item.todo_id}
            missingParameters={missingParams}
            missingSecretSlots={missingSecrets}
            missingConfigFiles={missingFiles}
            initialResources={environment.data?.resources ?? null}
            availableCapacity={environment.data?.available_capacity ?? null}
            envDetail={environment.data ?? null}
            disabledReason={disabledReason}
          />
        </div>
      )}
    </article>
  );
}
