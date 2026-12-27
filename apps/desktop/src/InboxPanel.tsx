import { useMemo } from "react";
import {
  ApprovalInboxCard, AttentionInboxCard, ConfigNeededInboxCard, HumanTestInboxCard, IncidentInboxCard,
} from "./components/InboxActionCard";
import {
  IconActivity, IconArrowUpRight, IconCheck, IconCheckCircle, IconChevronDown,
  IconPlus, IconRefresh, IconSearch, IconSettings,
} from "./components/Icons";
import { PipelineStrip } from "./components/PipelineStrip";
import { ActionButton, EmptyState, ErrorNotice, IdChip, StatusBadge, TimeText } from "./components/Primitives";
import type { AppNavigation } from "./lib/navigation";
import { TASK_ATTENTION_LABELS, TASK_STAGE_LABELS } from "./lib/status";
import { useScopedQuery } from "./lib/useScopedQuery";
import { useUxMode } from "./lib/uxMode";
import type { ModelConfigCatalogView, ProjectInbox, RepositoryListView } from "./types";
import type { Hub } from "./useHub";
import "./styles/inbox-create.css";

type StageTone = "done" | "active" | "warn" | "danger" | "pending";
interface HeroStage { key: string; title: string; tone: StageTone; desc: string }

interface HeroFocus {
  title: string;
  badgeValue: string;
  badgeLabel: string;
  summary: string;
  primaryLabel: string;
  onPrimary: () => void;
  stages: HeroStage[];
  taskId?: string | null;
  deliveryId?: string | null;
  releaseId?: string | null;
  planId?: string | null;
  incidentId?: string | null;
  bindingId?: string | null;
}

function shortBranch(ref?: string | null): string {
  if (!ref) return "main";
  return ref.replace(/^refs\/heads\//, "");
}

function buildFocusDelivery(
  inbox: ProjectInbox | null,
  nav: AppNavigation,
  onCreateTask: () => void,
  canCreateTask: boolean,
  hasEnvironment: boolean,
): HeroFocus | null {
  const incident = inbox?.incident_actions?.[0];
  if (incident) {
    return {
      title: `线上异常 · ${incident.environment_id}`,
      badgeValue: incident.status,
      badgeLabel: incident.severity === "critical" ? "严重故障" : "线上告警",
      summary: incident.diagnosis_summary || incident.impact,
      primaryLabel: "查看故障并处理",
      onPrimary: () => nav.openIncident(incident.incident_id),
      incidentId: incident.incident_id,
      deliveryId: incident.delivery_id,
      releaseId: incident.release_id,
      bindingId: incident.binding_id,
      stages: [
        { key: "dev", title: "1. 需求开发", tone: "done", desc: "已完成上线版本" },
        { key: "merge", title: "2. 验收合入", tone: "done", desc: "代码已合入" },
        { key: "test", title: "3. 预览人测", tone: "done", desc: "已通过发布前校验" },
        { key: "deploy", title: "4. 准备上线", tone: "done", desc: `已运行于 ${incident.environment_id}` },
        { key: "monitor", title: "5. 运行监测", tone: "danger", desc: incident.impact },
      ],
    };
  }

  const approval = inbox?.pending_approvals?.[0];
  if (approval) {
    return {
      title: approval.task_title || `待上线部署 · ${approval.environment_id}`,
      badgeValue: approval.readiness_ready ? "approval_pending" : "blocked",
      badgeLabel: approval.readiness_ready ? "待批准上线" : "待预检后上线",
      summary: `${approval.environment_id} 环境已就绪，批准后将自动执行部署并进入上线健康监测。`,
      primaryLabel: "查看并批准上线",
      onPrimary: () => nav.openPlan(approval.plan_id),
      taskId: approval.task_id,
      deliveryId: approval.delivery_id,
      planId: approval.plan_id,
      bindingId: approval.binding_id,
      stages: [
        { key: "dev", title: "1. 需求开发", tone: "done", desc: "已完成开发" },
        { key: "merge", title: "2. 验收合入", tone: "done", desc: "已完成验收合入" },
        { key: "test", title: "3. 预览人测", tone: "done", desc: "已通过测试确认" },
        { key: "deploy", title: "4. 准备上线", tone: "warn", desc: `等待批准上线到 ${approval.environment_id}` },
        { key: "monitor", title: "5. 运行监测", tone: "pending", desc: "部署完成后开始监测" },
      ],
    };
  }

  const configItem = inbox?.config_needed?.[0];
  if (configItem) {
    return {
      title: `${configItem.environment_id} · ${configItem.task_title || "待补充运行配置"}`,
      badgeValue: "waiting_input",
      badgeLabel: "待补充配置",
      summary: configItem.summary,
      primaryLabel: "补充环境配置",
      onPrimary: () => {
        if (nav.openConfigureEnvironment) {
          nav.openConfigureEnvironment(configItem.binding_id, configItem.release_id, configItem.delivery_id);
        } else {
          nav.openDeploy(configItem.binding_id, "environments");
        }
      },
      deliveryId: configItem.delivery_id,
      releaseId: configItem.release_id,
      bindingId: configItem.binding_id,
      stages: [
        { key: "dev", title: "1. 需求开发", tone: "done", desc: "开发已完成" },
        { key: "merge", title: "2. 验收合入", tone: "done", desc: "版本已生成" },
        { key: "test", title: "3. 预览人测", tone: "done", desc: "已完成前置检查" },
        { key: "deploy", title: "4. 准备上线", tone: "warn", desc: `缺少 ${configItem.environment_id} 运行配置` },
        { key: "monitor", title: "5. 运行监测", tone: "pending", desc: "上线后开始监测" },
      ],
    };
  }

  const humanTest = inbox?.human_tests?.[0];
  if (humanTest) {
    return {
      title: humanTest.title,
      badgeValue: humanTest.session_state ?? "awaiting_human",
      badgeLabel: "待预览人测",
      summary: humanTest.summary,
      primaryLabel: "进入预览人测",
      onPrimary: () => nav.openTask(humanTest.task_id, "human_test"),
      taskId: humanTest.task_id,
      deliveryId: humanTest.delivery_id,
      stages: [
        { key: "dev", title: "1. 需求开发", tone: "done", desc: "开发已完成" },
        { key: "merge", title: "2. 验收合入", tone: "done", desc: "自动验收已通过" },
        { key: "test", title: "3. 预览人测", tone: "warn", desc: "等待人工体验并提交结论" },
        { key: "deploy", title: "4. 准备上线", tone: "pending", desc: "通过后准备发布上线" },
        { key: "monitor", title: "5. 运行监测", tone: "pending", desc: "上线后持续健康监测" },
      ],
    };
  }

  const attention = inbox?.task_attentions?.[0];
  if (attention) {
    const isConflict = attention.attention.kind === "merge_conflict";
    const isFailed = attention.attention.kind === "failed";
    return {
      title: attention.title,
      badgeValue: isFailed ? "failed" : "blocked",
      badgeLabel: TASK_ATTENTION_LABELS[attention.attention.kind] ?? "需要处理",
      summary: attention.attention.summary,
      primaryLabel: isConflict ? "处理合并冲突" : "前往处理任务",
      onPrimary: () => {
        if (isConflict) nav.openMergeQueue(undefined, attention.task_id);
        else if (attention.attention.kind === "human_decision" || attention.attention.kind === "human_handoff") {
          nav.openTask(attention.task_id, "agent");
        } else {
          nav.openTask(attention.task_id);
        }
      },
      taskId: attention.task_id,
      deliveryId: attention.delivery_id,
      stages: [
        { key: "dev", title: "1. 需求开发", tone: isConflict ? "done" : isFailed ? "danger" : "warn", desc: isConflict ? "开发已提交" : attention.attention.summary },
        { key: "merge", title: "2. 验收合入", tone: isConflict ? "danger" : "pending", desc: isConflict ? "存在合并冲突" : "待当前事项解除" },
        { key: "test", title: "3. 预览人测", tone: "pending", desc: "合入后进行" },
        { key: "deploy", title: "4. 准备上线", tone: "pending", desc: "测试通过后上线" },
        { key: "monitor", title: "5. 运行监测", tone: "pending", desc: "上线后持续监测" },
      ],
    };
  }

  const pipeline = inbox?.running_pipelines?.[0];
  if (pipeline) {
    const step = pipeline.step_index;
    return {
      title: pipeline.title,
      badgeValue: pipeline.stage === "preparing_release" ? "preparing" : "running",
      badgeLabel: TASK_STAGE_LABELS[pipeline.stage] ?? pipeline.stage,
      summary: pipeline.progress_summary,
      primaryLabel: "查看实时进度",
      onPrimary: () => nav.openTask(pipeline.task_id),
      taskId: pipeline.task_id,
      deliveryId: pipeline.delivery_id,
      stages: [
        { key: "dev", title: "1. 需求开发", tone: step > 2 ? "done" : "active", desc: step > 2 ? "已完成开发" : "Agent 正在编写与联调" },
        { key: "merge", title: "2. 验收合入", tone: step > 4 ? "done" : step >= 3 ? "active" : "pending", desc: step > 4 ? "已验收合入" : step >= 3 ? "构建验收或合入中" : "等待开发完成" },
        { key: "test", title: "3. 预览人测", tone: step > 4 ? "done" : "pending", desc: step > 4 ? "已进入发布准备" : "按策略安排人测" },
        { key: "deploy", title: "4. 准备上线", tone: step >= 5 ? "active" : "pending", desc: step >= 5 ? "正在打包准备发布" : "合入后准备发布" },
        { key: "monitor", title: "5. 运行监测", tone: "pending", desc: "上线后持续健康监测" },
      ],
    };
  }

  if (!canCreateTask) return null;
  return {
    title: "当前全部畅通，随时开启下一轮交付",
    badgeValue: "healthy",
    badgeLabel: "就绪",
    summary: hasEnvironment
      ? "提交新需求后，系统将自动推进开发、验收合入、预览人测与部署上线，需要确认时会在此提醒。"
      : "现在就可以提交新需求启动开发；也可以先绑定部署环境，开发完成后一键上线。",
    primaryLabel: "新建需求",
    onPrimary: onCreateTask,
    stages: [
      { key: "dev", title: "1. 需求开发", tone: "pending", desc: "提出目标，Agent 自动实现" },
      { key: "merge", title: "2. 验收合入", tone: "pending", desc: "自动构建验证并合入" },
      { key: "test", title: "3. 预览人测", tone: "pending", desc: "隔离预览并确认结果" },
      { key: "deploy", title: "4. 准备上线", tone: "pending", desc: "补全配置并批准部署" },
      { key: "monitor", title: "5. 运行监测", tone: "pending", desc: "持续探针监测与故障自愈" },
    ],
  };
}

export function InboxPanel({
  hub, nav, onCreateTask,
}: {
  hub: Hub;
  nav: AppNavigation;
  onCreateTask: () => void;
}) {
  const { isExpert } = useUxMode();
  const overview = hub.overview;
  const inbox = hub.inbox;
  const project = overview?.project;
  const projectId = project?.project_id ?? "";
  const projectBase = projectId ? `/api/projects/${encodeURIComponent(projectId)}` : "";

  const modelsQuery = useScopedQuery<ModelConfigCatalogView>({
    hub,
    route: projectBase ? `${projectBase}/model-configs` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0inbox-models`,
    deps: [hub.domainRevs.project],
  });

  const reposQuery = useScopedQuery<RepositoryListView>({
    hub,
    route: projectBase ? `${projectBase}/repositories` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0inbox-repos`,
    deps: [hub.domainRevs.project],
  });

  const registeredRepos = useMemo(() => reposQuery.data?.items ?? [], [reposQuery.data]);
  if (!overview || !project) return null;

  const envCount = overview.counts.environments_total ?? hub.environments.length;
  const modelCatalog = modelsQuery.data;
  const hasModel = modelCatalog
    ? Boolean(modelCatalog.effective_default || modelCatalog.project_configs.some(cfg => cfg.enabled) || modelCatalog.global_configs.some(cfg => cfg.enabled))
    : null;
  const hasSource = reposQuery.data ? registeredRepos.length > 0 : null;
  const hasEnvironment = envCount > 0;

  const setupIncomplete = hasModel === false || hasSource === false || !hasEnvironment;
  const completedSteps = (hasModel === true ? 1 : 0) + (hasSource === true ? 1 : 0) + (hasEnvironment ? 1 : 0);

  const pipelines = inbox?.running_pipelines ?? [];
  const incidents = inbox?.incident_actions ?? [];
  const approvals = inbox?.pending_approvals ?? [];
  const configs = inbox?.config_needed ?? [];
  const attentions = inbox?.task_attentions ?? [];
  const humanTests = inbox?.human_tests ?? [];
  const actionCount = inbox?.action_required_count ?? 0;
  const workerOffline = hub.stackHealth?.worker.online === false;

  const latestRepo = registeredRepos[0];
  const latestBranch = shortBranch(latestRepo?.target_branch);
  const latestSha = latestRepo?.latest_commit?.slice(0, 7) ?? latestRepo?.latest_commit_summary?.sha?.slice(0, 7);

  const setupSteps = [
    {
      key: "models", num: "1", title: "配置 AI 模型", done: hasModel === true, pendingCheck: hasModel === null,
      desc: hasModel === true
        ? (modelCatalog?.effective_default ? `当前默认模型：${modelCatalog.effective_default.model_name}` : "已启用可用模型配置")
        : "配置项目或全局 AI 模型，供开发与排障 Agent 调用。",
      actionLabel: hasModel === true ? "查看模型" : "配置 AI 模型",
      onAction: () => nav.openSettings("models"),
    },
    {
      key: "source", num: "2", title: "接入代码仓库", done: hasSource === true, pendingCheck: hasSource === null,
      desc: hasSource === true ? `已登记源码 ${latestBranch}${latestSha ? ` (${latestSha})` : ""}` : "导入 Git 仓库或创建空白仓库，作为开发任务的起点。",
      actionLabel: hasSource === true ? "管理仓库" : "接入代码仓库",
      onAction: () => nav.openSettings("source"),
    },
    {
      key: "environment", num: "3", title: "接入节点并绑定环境", done: hasEnvironment, pendingCheck: false,
      desc: hasEnvironment ? `已绑定 ${envCount} 个部署环境` : "接入服务器节点并绑定部署环境，开发完成后即可发布上线。",
      actionLabel: hasEnvironment ? "查看环境" : "接入节点并绑定环境",
      onAction: () => nav.openDeploy(undefined, "environments"),
    },
  ];
  const firstPendingStepKey = setupSteps.find(step => !step.done && !step.pendingCheck)?.key;

  const focus = !setupIncomplete || actionCount > 0 || pipelines.length > 0
    ? buildFocusDelivery(inbox, nav, onCreateTask, hub.can("task.command"), hasEnvironment)
    : null;
  const hasFocusIds = Boolean(focus && (focus.deliveryId || focus.taskId || focus.releaseId || focus.planId || focus.incidentId || focus.bindingId));

  const handleRefresh = () => {
    void hub.refresh(undefined, undefined, { manual: true });
    void hub.refreshStackHealth();
    modelsQuery.reload();
    reposQuery.reload();
  };

  return (
    <div className="ch-single-pane ch-inbox-pane">
      <div className="ch-inbox-hero">
        <div className="ch-inbox-hero-text">
          <div className="ch-row ch-row-wrap">
            <h1 className="ch-inbox-title">{project.name} · 工作台</h1>
            {actionCount > 0 ? (
              <span className={`ch-nav-badge ${incidents.length > 0 ? "danger" : "warn"}`}>{actionCount} 项待处理</span>
            ) : setupIncomplete ? (
              <span className="ch-status warn">还差 {3 - completedSteps} 步准备</span>
            ) : (
              <span className="ch-status success">全部畅通</span>
            )}
          </div>
          <p className="ch-muted" style={{ margin: 0 }}>
            {actionCount > 0
              ? `当前有 ${actionCount} 项需要你处理${pipelines.length > 0 ? `，另有 ${pipelines.length} 个需求正在后台推进` : ""}。`
              : setupIncomplete
                ? "完成下方项目准备清单，即可顺畅提交需求、启动开发并部署上线。"
                : pipelines.length > 0
                  ? `有 ${pipelines.length} 个需求正在推进，需要确认时会在此提醒。`
                  : "从需求开发到上线监测的全流程进展都会集中展示在这里。"}
            {inbox?.captured_at && <span style={{ marginLeft: 8 }}>更新于 <TimeText value={inbox.captured_at} /></span>}
          </p>
        </div>

        <div className="ch-action-with-hint">
          {workerOffline && (
            <span className="ch-worker-pill"><span className="ch-worker-pill-dot" />Worker 离线，提交将排队</span>
          )}
          <div className="ch-btn-group">
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openSettings("general")} title="配置项目默认预算、开发方式与自动部署环境">
              <IconSettings size={13} />
              <span>项目设置</span>
            </button>
            <button type="button" className="ch-btn ch-btn-sm" disabled={hub.connection === "syncing"} onClick={handleRefresh}>
              <IconRefresh size={13} />
              <span>刷新</span>
            </button>
            <ActionButton variant="primary" disabled={!hub.can("task.command")} disabledReason={hub.whyCannot("task.command")} onClick={onCreateTask}>
              <IconPlus size={14} />
              <span>新建需求</span>
            </ActionButton>
          </div>
        </div>
      </div>

      {isExpert && (
        <div className="ch-expert-banner">
          <div className="ch-row ch-row-wrap">
            <strong>专家运维视图</strong>
            <span className="ch-code-tag">项目修订 r{project.revision}</span>
            <span className="ch-code-tag">权限修订 r{overview.permission_revision}</span>
            <span className="ch-code-tag">同步游标 #{overview.cursor}</span>
            <IdChip value={project.project_id} label="项目 ID" />
          </div>
          <div className="ch-btn-group">
            <button type="button" className="ch-btn ch-btn-xs" onClick={() => nav.openOperation()}>
              <IconSearch size={12} />
              <span>操作核对</span>
            </button>
            <button type="button" className="ch-btn ch-btn-xs" onClick={() => nav.openDrawer({ kind: "events" })}>
              <IconActivity size={12} />
              <span>业务事件流</span>
            </button>
          </div>
        </div>
      )}

      {hub.inboxError && <ErrorNotice code={hub.inboxError} prefix="读取待办汇总失败" />}

      {setupIncomplete && (
        <section className="ch-onboarding-card" aria-label="项目准备清单">
          <div className="ch-onboarding-head">
            <div className="ch-onboarding-title-row">
              <h2 className="ch-onboarding-title">项目准备清单</h2>
              <span className="ch-code-tag">已完成 {completedSteps} / 3</span>
            </div>
            <span className="ch-muted" style={{ fontSize: 12 }}>按顺序完成以下 3 步，即可开启完整研发与部署流程</span>
          </div>
          <div className="ch-onboarding-steps">
            {setupSteps.map(step => {
              const isPrimary = !step.done && step.key === firstPendingStepKey;
              return (
                <div key={step.key} className={`ch-onboarding-step ${step.done ? "done" : ""}`}>
                  <div className="ch-onboarding-step-top">
                    <span className="ch-onboarding-step-num" aria-hidden="true">{step.done ? <IconCheck size={12} /> : step.num}</span>
                    <div className="ch-onboarding-step-body">
                      <span className="ch-onboarding-step-name">{step.title}</span>
                      <span className="ch-onboarding-step-desc">{step.pendingCheck ? "正在检查配置状态…" : step.desc}</span>
                    </div>
                  </div>
                  <div className="ch-onboarding-step-foot">
                    <button type="button" className={`ch-btn ch-btn-sm ${isPrimary ? "ch-btn-primary" : ""}`} onClick={step.onAction}>
                      <span>{step.actionLabel}</span>
                      <IconArrowUpRight size={12} />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {/* 置顶单一交付进度主干卡 */}
      {focus && (
        <section className="ch-delivery-hero" aria-label="当前主干交付进度">
          <div className="ch-delivery-hero-head">
            <div className="ch-stack-xs" style={{ minWidth: 0, flex: 1 }}>
              <h2 className="ch-delivery-hero-title">
                <span>{focus.title}</span>
                <StatusBadge value={focus.badgeValue} label={focus.badgeLabel} />
              </h2>
              <p className="ch-delivery-hero-sub">{focus.summary}</p>
            </div>
            <div className="ch-delivery-hero-actions">
              {focus.deliveryId && (
                <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDelivery(focus.deliveryId!)}>
                  <span>完整交付链</span>
                  <IconArrowUpRight size={12} />
                </button>
              )}
              <button type="button" className="ch-btn ch-btn-primary" onClick={focus.onPrimary}>
                <span>{focus.primaryLabel}</span>
                <IconArrowUpRight size={13} />
              </button>
            </div>
          </div>

          <div className="ch-stage-track" aria-label="五阶段交付主干">
            {focus.stages.map(stage => (
              <div key={stage.key} className={`ch-stage-node ${stage.tone}`}>
                <div className="ch-stage-node-head">
                  <span className="ch-stage-node-dot" aria-hidden="true" />
                  <span>{stage.title}</span>
                </div>
                <div className="ch-stage-node-desc ch-truncate-2">{stage.desc}</div>
              </div>
            ))}
          </div>

          {hasFocusIds && (
            <details className="ch-expert-section" open={isExpert}>
              <summary>
                <span>展开底层明细（对象编号与技术入口）</span>
                <IconChevronDown size={13} />
              </summary>
              <div className="ch-expert-section-body">
                <div className="ch-row ch-row-wrap">
                  {focus.deliveryId && <IdChip value={focus.deliveryId} label="交付 ID" onClick={() => nav.openDelivery(focus.deliveryId!)} />}
                  {focus.taskId && <IdChip value={focus.taskId} label="任务 ID" onClick={() => nav.openTask(focus.taskId!)} />}
                  {focus.planId && <IdChip value={focus.planId} label="部署计划 ID" onClick={() => nav.openPlan(focus.planId!)} />}
                  {focus.releaseId && <IdChip value={focus.releaseId} label="版本 ID" onClick={() => nav.openRelease(focus.releaseId!)} />}
                  {focus.incidentId && <IdChip value={focus.incidentId} label="故障 ID" onClick={() => nav.openIncident(focus.incidentId!)} />}
                  {focus.bindingId && <IdChip value={focus.bindingId} label="环境绑定 ID" onClick={() => nav.openDeploy(focus.bindingId!, "environments")} />}
                </div>
              </div>
            </details>
          )}
        </section>
      )}

      <PipelineStrip pipelines={pipelines} nav={nav} workerOffline={workerOffline} />

      <section className="ch-section" aria-label="需要你处理的事项">
        <div className="ch-section-head">
          <h2 className="ch-section-title">待办事项</h2>
          {actionCount > 0 && (
            <span className="ch-muted">按优先级排列：线上故障 → 待批准上线 → 需补配置 → 待测试与卡住的任务</span>
          )}
        </div>

        {!inbox && !hub.inboxError ? (
          <EmptyState title="正在加载待办汇总…" />
        ) : actionCount === 0 ? (
          <div className="ch-card">
            <EmptyState
              icon={<IconCheckCircle size={22} />}
              title={setupIncomplete && (hasSource === false || hasModel === false) ? "暂无待办，先完成项目准备" : "当前没有需要你处理的事项"}
              description={
                hasModel === false
                  ? "请先配置至少一个可用的 AI 模型，随后接入代码仓库即可开始新建需求。"
                  : hasSource === false
                    ? "请先为项目接入代码仓库，完成后就可以直接提交研发需求。"
                    : pipelines.length > 0
                      ? "需要补充配置、人工测试或批准部署时，这里会自动出现待办卡片。"
                      : "点击「新建需求」填写目标，即可启动开发并在此查看待确认事项。"
              }
              action={
                hasModel === false ? (
                  <button type="button" className="ch-btn ch-btn-primary" onClick={() => nav.openSettings("models")}>
                    <span>配置 AI 模型</span>
                    <IconArrowUpRight size={13} />
                  </button>
                ) : hasSource === false ? (
                  <button type="button" className="ch-btn ch-btn-primary" onClick={() => nav.openSettings("source")}>
                    <span>接入代码仓库</span>
                    <IconArrowUpRight size={13} />
                  </button>
                ) : (
                  <div className="ch-btn-group">
                    <ActionButton variant="primary" disabled={!hub.can("task.command")} disabledReason={hub.whyCannot("task.command")} onClick={onCreateTask}>
                      <IconPlus size={13} />
                      <span>新建需求</span>
                    </ActionButton>
                    <button type="button" className="ch-btn" onClick={() => nav.openDeploy(undefined, "environments")}>
                      {hasEnvironment ? "查看发布与环境" : "绑定部署环境"}
                    </button>
                  </div>
                )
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
                key={item.todo_id ?? `${item.delivery_id ?? ""}:${item.binding_id}:${item.release_id}`}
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
