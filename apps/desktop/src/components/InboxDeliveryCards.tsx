import { useEffect, useRef, useState } from "react";
import type { AgentSummary } from "../agent-contract.generated";
import { objectPath, taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { useScopedQuery } from "../lib/useScopedQuery";
import type { EnvironmentView, InboxConfigNeeded, InboxPendingApproval, Task } from "../types";
import type { Hub } from "../useHub";
import { ApproveDeploymentModal } from "./ApproveDeploymentModal";
import { IconAlert, IconArrowUpRight, IconCheckCircle, IconChevronDown, IconCode, IconRocket } from "./Icons";
import { MissingConfigForm } from "./MissingConfigForm";
import { ActionButton, StatusBadge, TimeText } from "./Primitives";

const CHECK_LABELS: Record<string, string> = {
  https: "HTTPS 服务",
  archive: "制品归档",
  resources: "资源配额",
  configuration: "运行配置",
  callback: "节点回连",
  plan: "计划与环境",
};

function pickPrimaryWorkItemId(task?: Task): string | undefined {
  if (!task) return undefined;
  if (task.latest_composition?.work_item_id) return task.latest_composition.work_item_id;
  return task.work_items.find(w => w.assignment?.key === "integration")?.work_item_id
    ?? task.work_items.find(w => Boolean(w.submitted_candidate_id))?.work_item_id
    ?? task.work_items.find(w => w.state === "accepted" || w.state === "submitted")?.work_item_id
    ?? task.work_items[0]?.work_item_id;
}

export function ApprovalDiffButton({
  hub,
  nav,
  taskId,
  title,
  variant = "default",
  className,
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

  useEffect(() => {
    setUnavailable(false);
  }, [taskId]);

  if (!taskId) return null;

  const canRead = Boolean(
    hub.snapshot?.available_actions.includes("operation.query")
    && hub.snapshot?.available_actions.includes("resource.read"),
  );
  const task = hub.tasks.find(item => item.task_id === taskId);
  const primaryWorkItemId = pickPrimaryWorkItemId(task);
  const reason = !canRead
    ? "当前账号没有查看代码差异的权限"
    : !hub.generation
      ? "尚未连接到 Hub"
      : undefined;

  const handleOpenDiff = async () => {
    if (reason || resolving) return;
    const drawerTitle = title ?? (task ? `${task.declaration.title} · 代码差异` : "代码差异");
    if (task && task.work_items.length === 1 && primaryWorkItemId) {
      nav.openDrawer({
        kind: "diff",
        taskId,
        workItemId: primaryWorkItemId,
        title: drawerTitle,
      });
      return;
    }

    setResolving(true);
    let targetWorkItemId = primaryWorkItemId;
    try {
      const summary = await hub.query<AgentSummary>(
        `${taskPath(taskId)}/agent-summary`,
        () => mountedRef.current,
      );
      const materialized = summary.work_items.filter(item => Boolean(item.materialization_operation_id));
      const integrationId = task?.latest_composition?.work_item_id
        ?? task?.work_items.find(w => w.assignment?.key === "integration")?.work_item_id;
      const matchedIntegration = integrationId
        ? materialized.find(item => item.work_item_id === integrationId)?.work_item_id
        : undefined;
      targetWorkItemId = matchedIntegration
        ?? materialized[0]?.work_item_id
        ?? primaryWorkItemId
        ?? summary.work_items[0]?.work_item_id;
    } catch {
      // 查询摘要失败时回退到任务主工作项
    } finally {
      if (mountedRef.current) setResolving(false);
    }

    if (!mountedRef.current) return;
    if (targetWorkItemId) {
      nav.openDrawer({
        kind: "diff",
        taskId,
        workItemId: targetWorkItemId,
        title: drawerTitle,
      });
    } else {
      setUnavailable(true);
    }
  };

  const disabledReason = reason ?? (unavailable ? "该任务暂无可对比的工作区改动" : undefined);

  return (
    <ActionButton
      size="sm"
      variant={variant}
      className={className}
      disabled={!!disabledReason || resolving}
      disabledReason={disabledReason}
      onClick={() => { void handleOpenDiff(); }}
    >
      <IconCode size={12} />
      <span>{resolving ? "读取差异…" : unavailable ? "暂无代码差异" : "查看代码差异"}</span>
    </ActionButton>
  );
}

export function ApprovalChangeDetails({
  item,
  defaultOpen = false,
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
  const summaryTitle = summaryParts.length > 0
    ? `改动明细（${summaryParts.join(" · ")}）`
    : "任务说明与构建方式";

  return (
    <details className="ch-disclosure" open={defaultOpen}>
      <summary>
        <span>{summaryTitle}</span>
        <IconChevronDown size={13} />
      </summary>
      <div className="ch-disclosure-body ch-form-stack" style={{ gap: 8 }}>
        {nodeBuild && (
          <div className="ch-change-goal">目标机已使用源码构建镜像，部署时会直接在本机加载。</div>
        )}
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
              {highlights.map((text, idx) => (
                <li key={`${idx}-${text.slice(0, 24)}`}>{text}</li>
              ))}
            </ul>
          </div>
        )}
        {paths.length > 0 && (
          <div className="ch-change-block">
            <span className="ch-change-label">涉及路径（{paths.length}）</span>
            <div className="ch-path-chips">
              {paths.map(path => (
                <span key={path} className="ch-code-inline ch-path-chip">{path}</span>
              ))}
            </div>
          </div>
        )}
      </div>
    </details>
  );
}

export function ApprovalInboxCard({
  hub,
  projectId,
  item,
  nav,
}: {
  hub: Hub;
  projectId: string;
  item: InboxPendingApproval;
  nav: AppNavigation;
}) {
  const [approveOpen, setApproveOpen] = useState(false);

  const workerOffline = hub.stackHealth?.worker.online === false;
  const approveLockKey = `plan:${item.plan_id}:approve`;
  const failedChecks = item.readiness?.checks.filter(c => !c.passed) ?? [];
  const displayTitle = item.task_title
    || (item.source_revision_id ? `源码发布 · ${shortenId(item.source_revision_id, 10)}` : `源码发布 · ${item.source_commit.slice(0, 8)}`);
  const disabledReason = !item.can_approve
    ? "当前账号没有批准部署的权限"
    : hub.whyCannot("deployment.approve", approveLockKey);

  return (
    <article className={`ch-inbox-card ${item.has_database_migration ? "accent-warn" : "accent-info"}`}>
      <div className="ch-inbox-card-head">
        <div className="ch-inbox-card-title-group">
          <span className="ch-inbox-kind-pill info">
            <IconRocket size={12} />
            待批准上线
          </span>
          <h3 className="ch-inbox-card-title">{displayTitle}</h3>
          <StatusBadge
            value={item.readiness_ready ? "passed" : item.readiness ? "failed" : "pending"}
            label={item.readiness_ready ? "预检通过" : item.readiness ? `预检 ${failedChecks.length} 项未通过` : "待预检"}
            domain="deployment"
          />
        </div>
        <div className="ch-action-with-hint">
          {workerOffline && (
            <span className="ch-worker-pill">
              <span className="ch-worker-pill-dot" />
              Worker 离线，提交将排队
            </span>
          )}
          <div className="ch-btn-group">
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(item.plan_id)}>
              <span>查看计划</span>
              <IconArrowUpRight size={12} />
            </button>
            <ActionButton
              variant="primary"
              size="sm"
              disabled={!!disabledReason}
              disabledReason={disabledReason}
              onClick={() => setApproveOpen(true)}
            >
              <IconCheckCircle size={13} />
              <span>{item.readiness_ready ? "批准部署" : "预检并批准"}</span>
            </ActionButton>
          </div>
        </div>
      </div>

      <p className="ch-inbox-summary">{item.change_summary}</p>

      <div className="ch-inbox-meta-row">
        <span>环境 <strong>{item.environment_id}</strong> ({item.target_id})</span>
        {item.services && item.services.length > 0 && (
          <span>服务：{item.services.join("、")}</span>
        )}
        <span className={`ch-code-tag ${item.has_database_migration ? "ch-inbox-tag-danger" : ""}`}>
          {item.has_database_migration
            ? `含数据库迁移（${item.from_database_revision ?? "空"} → ${item.target_database_revision}）`
            : "无数据库迁移"}
        </span>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
          <span>提交</span>
          <span className="ch-code-inline">{item.source_commit.slice(0, 8)}</span>
          {item.task_id && (
            <ApprovalDiffButton
              hub={hub}
              nav={nav}
              taskId={item.task_id}
              title={`${displayTitle} · 代码差异`}
              variant="ghost"
              className="ch-inbox-inline-diff"
            />
          )}
        </span>
        {item.delivery_id && (
          <span className="ch-code-tag">交付 {shortenId(item.delivery_id, 12, 4)}</span>
        )}
        <span>截止 <TimeText value={item.start_before} mode="countdown" /></span>
      </div>

      <ApprovalChangeDetails item={item} />

      {item.readiness && (
        <details className="ch-disclosure">
          <summary>
            <span>
              部署前预检明细（{item.readiness.checks.filter(c => c.passed).length}/{item.readiness.checks.length} 项通过）
            </span>
            <IconChevronDown size={13} />
          </summary>
          <div className="ch-disclosure-body ch-checklist">
            {item.readiness.checks.map((chk, idx) => (
              <div key={`${chk.kind}-${chk.role ?? idx}`} className="ch-check-row">
                <span>
                  <strong>{CHECK_LABELS[chk.kind] ?? chk.kind}</strong>
                  {chk.role ? ` · ${chk.role}` : ""}：{chk.detail}
                </span>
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
  hub,
  projectId,
  item,
  nav,
}: {
  hub: Hub;
  projectId: string;
  item: InboxConfigNeeded;
  nav: AppNavigation;
}) {
  const [formOpen, setFormOpen] = useState(false);
  const environment = useScopedQuery<EnvironmentView>({
    hub,
    route: objectPath(projectId, "environments", item.binding_id),
    enabled: formOpen,
    deps: [hub.domainRevs.environments[item.binding_id]],
  });

  const workerOffline = hub.stackHealth?.worker.online === false;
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
    || (item.source_revision_id ? `源码 ${shortenId(item.source_revision_id, 10)}` : shortenId(item.release_id, 12, 6));

  return (
    <article className="ch-inbox-card accent-warn">
      <div className="ch-inbox-card-head">
        <div className="ch-inbox-card-title-group">
          <span className="ch-inbox-kind-pill warn">
            <IconAlert size={12} />
            需补充配置
          </span>
          <h3 className="ch-inbox-card-title">{item.environment_id} · {displayTitle}</h3>
        </div>
        <div className="ch-action-with-hint">
          {workerOffline && (
            <span className="ch-worker-pill">
              <span className="ch-worker-pill-dot" />
              Worker 离线，提交将排队
            </span>
          )}
          <div className="ch-btn-group">
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openRelease(item.release_id)}>
              <span>查看版本</span>
              <IconArrowUpRight size={12} />
            </button>
            <button
              type="button"
              className="ch-btn ch-btn-sm ch-btn-primary"
              onClick={() => setFormOpen(prev => !prev)}
            >
              <span>{formOpen ? "收起表单" : "补充配置"}</span>
            </button>
          </div>
        </div>
      </div>

      <p className="ch-inbox-summary">{item.summary}</p>

      <div className="ch-inbox-meta-row">
        <span>环境 <strong>{item.environment_id}</strong> ({item.target_id})</span>
        {item.delivery_id && (
          <span className="ch-code-tag">交付 {shortenId(item.delivery_id, 12, 4)}</span>
        )}
        {affectedServices.length > 0 && (
          <span>服务：{affectedServices.join("、")}</span>
        )}
        {missingCounts.length > 0 && (
          <span className="ch-code-tag ch-tag-warn">缺少 {missingCounts.join(" · ")}</span>
        )}
        <button
          type="button"
          className="ch-btn ch-btn-sm ch-btn-ghost ch-inbox-inline-diff"
          onClick={() => nav.openDeploy(item.binding_id, "environments")}
        >
          <span>打开环境页</span>
          <IconArrowUpRight size={11} />
        </button>
      </div>

      <details
        className="ch-disclosure"
        open={formOpen}
        onToggle={e => {
          const next = e.currentTarget.open;
          setFormOpen(prev => (prev === next ? prev : next));
        }}
      >
        <summary>
          <span>
            {item.delivery_id ? "补充缺失配置并自动续跑原交付" : "填写缺失配置并生成部署计划"}
            {missingCounts.length > 0 ? `（${missingCounts.join("、")}）` : ""}
          </span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-disclosure-body">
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
      </details>
    </article>
  );
}
