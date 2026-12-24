import { useState } from "react";
import { objectPath } from "../api";
import { approvalExpiry } from "../lib/hubTime";
import type { AppNavigation } from "../lib/navigation";
import type { InboxConfigNeeded, InboxPendingApproval } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconAlert, IconArrowUpRight, IconCheckCircle, IconChevronDown, IconCode, IconRocket } from "./Icons";
import { MissingConfigForm } from "./MissingConfigForm";
import { ActionButton, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";

const CHECK_LABELS: Record<string, string> = {
  https: "HTTPS 服务",
  archive: "制品归档",
  resources: "资源配额",
  configuration: "运行配置",
  callback: "节点回连",
  plan: "计划与环境",
};

const COLLAPSED_PATH_COUNT = 6;

export function ApprovalDiffButton({ hub, nav, taskId }: { hub: Hub; nav: AppNavigation; taskId: string }) {
  const canRead = hub.snapshot?.available_actions.includes("operation.query");
  const hasTask = hub.tasks.some(task => task.task_id === taskId);
  const reason = !canRead ? "当前账号没有查询操作权限，无法查看代码差异"
    : !hasTask ? "关联任务不在当前项目的任务列表中" : undefined;
  return (
    <ActionButton
      size="sm"
      disabled={!!reason}
      disabledReason={reason}
      onClick={() => nav.openTask(taskId, "overview", { openDiff: true })}
    >
      <IconCode size={12} />
      <span>查看代码差异</span>
    </ActionButton>
  );
}

export function ApprovalChangeDetails({ item }: { item: InboxPendingApproval }) {
  const [pathsExpanded, setPathsExpanded] = useState(false);
  const goal = item.task_goal_summary?.trim() ?? "";
  const showGoal = goal.length > 0 && goal !== item.task_title.trim();
  const highlights = item.change_highlights ?? [];
  const paths = item.changed_paths ?? [];

  const nodeBuild = item.readiness?.checks.some(check => check.code === "deployment_node_archive_registered");
  if (!nodeBuild && !showGoal && highlights.length === 0 && paths.length === 0) return null;

  const visiblePaths = pathsExpanded ? paths : paths.slice(0, COLLAPSED_PATH_COUNT);
  const hiddenCount = paths.length - COLLAPSED_PATH_COUNT;

  return (
    <div className="ch-change-details">
      {nodeBuild && <div className="ch-change-goal">目标机已用源码构建镜像，部署时直接在本机加载。</div>}
      {showGoal && (
        <div className="ch-change-goal">
          <span className="ch-change-label">任务目标：</span>
          <span>{goal}</span>
        </div>
      )}
      {highlights.length > 0 && (
        <div className="ch-change-block">
          <span className="ch-change-label">交付改动要点</span>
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
            {visiblePaths.map(path => (
              <span key={path} className="ch-code-inline ch-path-chip">{path}</span>
            ))}
            {hiddenCount > 0 && (
              <button
                type="button"
                className="ch-btn ch-btn-sm ch-btn-ghost"
                onClick={() => setPathsExpanded(v => !v)}
              >
                {pathsExpanded ? "收起路径" : `展开其余 ${hiddenCount} 项`}
              </button>
            )}
          </div>
        </div>
      )}
    </div>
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
  const [preset, setPreset] = useState<"auto" | "15" | "30" | "60">("auto");
  const [submitting, setSubmitting] = useState(false);
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [error, setError] = useState("");

  const route = `${objectPath(projectId, "deployment-plans", item.plan_id)}/approvals`;
  const failedChecks = item.readiness?.checks.filter(c => !c.passed) ?? [];
  const disabledReason = !item.can_approve
    ? "当前账号没有批准部署的权限"
    : hub.whyCannot("deployment.approve")
      ?? (!item.readiness_ready ? "部署前预检未通过或尚未完成，请先查看计划详情" : undefined);

  const approve = async () => {
    setError("");
    setSubmitting(true);
    const body: Record<string, unknown> = { plan_digest: item.plan_digest };
    if (preset !== "auto") {
      body.expires_at = approvalExpiry(Date.parse(item.start_before), Number(preset), hub.now());
    }
    const outcome = await hub.command(route, body);
    setSubmitting(false);
    setConfirmOpen(false);
    if (outcome.ok) void hub.refreshInbox();
    else if (outcome.error) setError(outcome.error);
  };

  return (
    <article className="ch-inbox-card accent-info">
      <div className="ch-inbox-card-head">
        <div className="ch-inbox-card-title-group">
          <span className="ch-inbox-kind-pill info"><IconRocket size={12} />待批准上线</span>
          <h3 className="ch-inbox-card-title">{item.task_title}</h3>
          <StatusBadge
            value={item.readiness_ready ? "passed" : item.readiness ? "failed" : "pending"}
            label={item.readiness_ready ? "预检全部通过" : item.readiness ? `预检有 ${failedChecks.length} 项未通过` : "待预检"}
          />
        </div>
        <div className="ch-btn-group">
          <ApprovalDiffButton hub={hub} nav={nav} taskId={item.task_id} />
          <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(item.plan_id)}>
            <span>计划详情</span>
            <IconArrowUpRight size={12} />
          </button>
          <ActionButton
            variant="primary"
            size="sm"
            disabled={!!disabledReason || submitting}
            disabledReason={disabledReason}
            onClick={() => setConfirmOpen(true)}
          >
            <IconCheckCircle size={13} />
            <span>{submitting ? "批准中…" : "批准部署"}</span>
          </ActionButton>
        </div>
      </div>

      <p className="ch-inbox-summary">{item.change_summary}</p>

      <div className="ch-inbox-meta-row">
        <span>目标环境 <strong>{item.environment_id}</strong> ({item.target_id})</span>
        <span>提交 <span className="ch-code-inline">{item.source_commit.slice(0, 8)}</span></span>
        {item.services && item.services.length > 0 && (
          <span>服务：{item.services.join("、")}</span>
        )}
        <span className={`ch-code-tag ${item.has_database_migration ? "ch-tag-warn" : ""}`}>
          {item.has_database_migration
            ? `含数据库迁移 (${item.from_database_revision ?? "空"} → ${item.target_database_revision})`
            : "无数据库迁移"}
        </span>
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
                <StatusBadge value={chk.passed ? "passed" : "failed"} label={chk.passed ? "通过" : "未通过"} />
              </div>
            ))}
          </div>
        </details>
      )}

      {error && <ErrorNotice code={error} prefix="批准部署失败" />}

      <ConfirmDialog
        open={confirmOpen}
        title={`确认批准部署到「${item.environment_id}」？`}
        confirmLabel="确认批准并开始部署"
        danger={false}
        busy={submitting}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>{item.change_summary}</p>
            <div className="ch-field">
              <span className="ch-field-label">批准有效期</span>
              <div className="ch-preset-row">
                {([
                  ["auto", "默认（30 分钟内自动计算）"],
                  ["15", "15 分钟"],
                  ["30", "30 分钟"],
                  ["60", "60 分钟"],
                ] as const).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={`ch-preset-btn ${preset === key ? "active" : ""}`}
                    onClick={() => setPreset(key)}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <span className="ch-field-hint">批准后立即下发到目标节点执行。</span>
            </div>
          </div>
        }
        onCancel={() => { if (!submitting) setConfirmOpen(false); }}
        onConfirm={() => { void approve(); }}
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
  const disabledReason = !item.can_manage
    ? "补充环境配置需要项目管理权限"
    : hub.whyCannot("project.manage");
  const affectedServices = [...new Set([
    ...(item.missing_parameters ?? []).flatMap(slot => slot.services),
    ...(item.missing_secret_slots ?? []).flatMap(slot => slot.services),
    ...(item.missing_config_files ?? []).flatMap(slot => slot.services),
  ])];

  return (
    <article className="ch-inbox-card accent-warn">
      <div className="ch-inbox-card-head">
        <div className="ch-inbox-card-title-group">
          <span className="ch-inbox-kind-pill warn"><IconAlert size={12} />需补充新配置</span>
          <h3 className="ch-inbox-card-title">{item.environment_id} · {item.task_title}</h3>
        </div>
        <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDeploy(item.binding_id)}>
          <span>查看环境</span>
          <IconArrowUpRight size={12} />
        </button>
      </div>

      <p className="ch-inbox-summary">{item.summary}</p>
      <div className="ch-inbox-meta-row">
        <span>目标节点 <strong>{item.target_id}</strong></span>
        {affectedServices.length > 0 && (
          <span>涉及服务：{affectedServices.join("、")}</span>
        )}
        <IdChip value={item.release_id} label="新版本" onClick={() => nav.openObject(item.release_id)} />
      </div>

      <MissingConfigForm
        hub={hub}
        projectId={projectId}
        bindingId={item.binding_id}
        releaseId={item.release_id}
        missingParameters={item.missing_parameters ?? []}
        missingSecretSlots={item.missing_secret_slots ?? []}
        missingConfigFiles={item.missing_config_files ?? []}
        disabledReason={disabledReason}
      />
    </article>
  );
}
