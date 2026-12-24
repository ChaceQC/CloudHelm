import {
  ApprovalInboxCard, AttentionInboxCard, ConfigNeededInboxCard, HumanTestInboxCard, IncidentInboxCard,
} from "./components/InboxActionCard";
import { IconCheckCircle, IconPlus, IconRefresh, IconSettings } from "./components/Icons";
import { PipelineStrip } from "./components/PipelineStrip";
import { ActionButton, EmptyState, ErrorNotice, TimeText } from "./components/Primitives";
import type { AppNavigation } from "./lib/navigation";
import type { Hub } from "./useHub";

export function InboxPanel({
  hub,
  nav,
  onCreateTask,
}: {
  hub: Hub;
  nav: AppNavigation;
  onCreateTask: () => void;
}) {
  const snapshot = hub.snapshot;
  const inbox = hub.inbox;
  if (!snapshot) return null;

  const project = snapshot.project;
  const pipelines = inbox?.running_pipelines ?? [];
  const incidents = inbox?.incident_actions ?? [];
  const approvals = inbox?.pending_approvals ?? [];
  const configs = inbox?.config_needed ?? [];
  const attentions = inbox?.task_attentions ?? [];
  const humanTests = inbox?.human_tests ?? [];
  const actionCount = inbox?.action_required_count ?? 0;

  return (
    <div className="ch-single-pane ch-inbox-pane">
      <div className="ch-inbox-hero">
        <div className="ch-inbox-hero-text">
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <h1 className="ch-inbox-title">{project.name} · 待办总览</h1>
            {actionCount > 0 ? (
              <span className={`ch-nav-badge ${incidents.length > 0 ? "danger" : "warn"}`}>
                {actionCount} 项待处理
              </span>
            ) : (
              <span className="ch-status success">全部畅通</span>
            )}
          </div>
          <p className="ch-muted" style={{ margin: 0 }}>
            {actionCount > 0
              ? `当前有 ${actionCount} 项需要你拍板${pipelines.length > 0 ? `，另有 ${pipelines.length} 个需求正在后台自动推进` : ""}。`
              : pipelines.length > 0
                ? `有 ${pipelines.length} 个需求正在处理。可在下方查看各项进度和需要你确认的事项。`
                : "提交需求后，可在这里查看任务进度和需要你确认的事项。"}
            {inbox?.captured_at && (
              <span style={{ marginLeft: 8 }}>更新于 <TimeText value={inbox.captured_at} /></span>
            )}
          </p>
        </div>

        <div className="ch-btn-group">
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            onClick={() => nav.openSettings("general")}
            title="配置项目默认预算、协作方式与自动部署环境"
          >
            <IconSettings size={13} />
            <span>自动化设置</span>
          </button>
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={hub.connection === "syncing"}
            onClick={() => { void hub.refresh(); }}
          >
            <IconRefresh size={13} />
            <span>刷新</span>
          </button>
          <ActionButton
            variant="primary"
            disabled={!hub.can("task.command")}
            disabledReason={hub.whyCannot("task.command")}
            onClick={onCreateTask}
          >
            <IconPlus size={14} />
            <span>新建需求</span>
          </ActionButton>
        </div>
      </div>

      {hub.inboxError && <ErrorNotice code={hub.inboxError} prefix="读取待办汇总失败" />}

      <PipelineStrip pipelines={pipelines} nav={nav} />

      <section className="ch-section" aria-label="需要你处理的事项">
        <div className="ch-section-head">
          <h2 className="ch-section-title">需要你拍板</h2>
          {actionCount > 0 && (
            <span className="ch-muted">按优先级排列：线上故障 → 待上线部署 → 缺配置 → 卡住的任务</span>
          )}
        </div>

        {!inbox && !hub.inboxError ? (
          <EmptyState title="正在加载待办汇总…" />
        ) : actionCount === 0 ? (
          <div className="ch-card">
            <EmptyState
              icon={<IconCheckCircle size={22} />}
              title="当前没有需要你处理的事项"
              description={
                pipelines.length > 0
                  ? "需要补充信息、人工测试或批准部署时，这里会显示提醒。"
                  : "点击「新建需求」选择项目源码、查看部署要求或启动开发。"
              }
              action={
                <div className="ch-btn-group">
                  <ActionButton
                    variant="primary"
                    disabled={!hub.can("task.command")}
                    disabledReason={hub.whyCannot("task.command")}
                    onClick={onCreateTask}
                  >
                    <IconPlus size={13} />
                    <span>新建需求</span>
                  </ActionButton>
                  <button type="button" className="ch-btn" onClick={() => nav.goPage("deploy")}>
                    查看发布与环境
                  </button>
                </div>
              }
            />
          </div>
        ) : (
          <div className="ch-inbox-card-list">
            {incidents.map(item => (
              <IncidentInboxCard key={item.incident_id} hub={hub} projectId={project.project_id} item={item} nav={nav} />
            ))}
            {approvals.map(item => (
              <ApprovalInboxCard key={item.plan_id} hub={hub} projectId={project.project_id} item={item} nav={nav} />
            ))}
            {configs.map(item => (
              <ConfigNeededInboxCard
                key={`${item.binding_id}:${item.release_id}`}
                hub={hub}
                projectId={project.project_id}
                item={item}
                nav={nav}
              />
            ))}
            {humanTests.map(item => (
              <HumanTestInboxCard key={item.task_id} item={item} nav={nav} />
            ))}
            {attentions.map(item => (
              <AttentionInboxCard key={item.task_id} hub={hub} item={item} nav={nav} />
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
