import { useMemo } from "react";
import {
  ApprovalInboxCard, AttentionInboxCard, ConfigNeededInboxCard, HumanTestInboxCard, IncidentInboxCard,
} from "./components/InboxActionCard";
import { IconArrowUpRight, IconCheck, IconCheckCircle, IconPlus, IconRefresh, IconSettings } from "./components/Icons";
import { PipelineStrip } from "./components/PipelineStrip";
import { ActionButton, EmptyState, ErrorNotice, TimeText } from "./components/Primitives";
import type { AppNavigation } from "./lib/navigation";
import { useScopedQuery } from "./lib/useScopedQuery";
import type { ModelConfigCatalogView, SourceImportListView } from "./types";
import type { Hub } from "./useHub";
import "./styles/phase4-inbox-create.css";

function shortBranch(ref?: string | null): string {
  if (!ref) return "main";
  return ref.replace(/^refs\/heads\//, "");
}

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
  const project = snapshot?.project;
  const projectId = project?.project_id ?? "";
  const projectBase = projectId ? `/api/projects/${encodeURIComponent(projectId)}` : "";

  const modelsQuery = useScopedQuery<ModelConfigCatalogView>({
    hub,
    route: projectBase ? `${projectBase}/model-configs` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0inbox-models`,
    deps: [hub.domainRevs.project],
  });

  const sourcesQuery = useScopedQuery<SourceImportListView>({
    hub,
    route: projectBase ? `${projectBase}/source-imports` : undefined,
    enabled: Boolean(projectBase),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0inbox-sources`,
    deps: [hub.domainRevs.project],
  });

  const environments = useMemo(
    () => (snapshot?.objects ?? []).filter(obj => obj.kind === "environment"),
    [snapshot?.objects],
  );
  const registeredSources = useMemo(
    () => (sourcesQuery.data?.items ?? []).filter(item => item.state === "registered"),
    [sourcesQuery.data],
  );

  if (!snapshot || !project) return null;

  const modelCatalog = modelsQuery.data;
  const hasModel = modelCatalog
    ? Boolean(
      modelCatalog.effective_default
      || modelCatalog.project_configs.some(cfg => cfg.enabled)
      || modelCatalog.global_configs.some(cfg => cfg.enabled),
    )
    : null;
  const hasSource = sourcesQuery.data ? registeredSources.length > 0 : null;
  const hasEnvironment = environments.length > 0;

  const setupIncomplete = hasModel === false || hasSource === false || !hasEnvironment;
  const setupReady = hasModel === true && hasSource === true && hasEnvironment;
  const completedSteps = (hasModel === true ? 1 : 0) + (hasSource === true ? 1 : 0) + (hasEnvironment ? 1 : 0);

  const pipelines = inbox?.running_pipelines ?? [];
  const incidents = inbox?.incident_actions ?? [];
  const approvals = inbox?.pending_approvals ?? [];
  const configs = inbox?.config_needed ?? [];
  const attentions = inbox?.task_attentions ?? [];
  const humanTests = inbox?.human_tests ?? [];
  const actionCount = inbox?.action_required_count ?? 0;
  const workerOffline = hub.stackHealth?.worker.online === false;

  const latestSource = registeredSources[0];
  const latestBranch = shortBranch(latestSource?.source.target_branch || latestSource?.git_ref);
  const latestSha = latestSource?.latest_commit?.sha?.slice(0, 7)
    ?? latestSource?.registration?.source_ref.revision.slice(0, 7);

  const setupSteps = [
    {
      key: "models",
      num: "1",
      title: "配置 AI 模型",
      done: hasModel === true,
      pendingCheck: hasModel === null,
      desc: hasModel === true
        ? (modelCatalog?.effective_default
          ? `当前默认模型：${modelCatalog.effective_default.model_name}`
          : "已启用可用模型配置")
        : "配置项目或全局 AI 模型，供开发与排障 Agent 调用。",
      actionLabel: hasModel === true ? "查看模型" : "配置 AI 模型",
      onAction: () => nav.openSettings("models"),
    },
    {
      key: "source",
      num: "2",
      title: "接入代码仓库",
      done: hasSource === true,
      pendingCheck: hasSource === null,
      desc: hasSource === true
        ? `已登记源码 ${latestBranch}${latestSha ? ` (${latestSha})` : ""}`
        : "导入 Git 仓库或创建空白仓库，作为开发任务的起点。",
      actionLabel: hasSource === true ? "管理仓库" : "接入代码仓库",
      onAction: () => nav.openSettings("source"),
    },
    {
      key: "environment",
      num: "3",
      title: "接入节点并绑定环境",
      done: hasEnvironment,
      pendingCheck: false,
      desc: hasEnvironment
        ? `已绑定 ${environments.length} 个部署环境`
        : "接入服务器节点并绑定部署环境，开发完成后即可发布上线。",
      actionLabel: hasEnvironment ? "查看环境" : "接入节点并绑定环境",
      onAction: () => nav.openDeploy(undefined, "environments"),
    },
  ];
  const firstPendingStepKey = setupSteps.find(step => !step.done && !step.pendingCheck)?.key;

  const handleRefresh = () => {
    void hub.refresh(undefined, undefined, { manual: true });
    void hub.refreshStackHealth();
    modelsQuery.reload();
    sourcesQuery.reload();
  };

  return (
    <div className="ch-single-pane ch-inbox-pane">
      <div className="ch-inbox-hero">
        <div className="ch-inbox-hero-text">
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <h1 className="ch-inbox-title">{project.name} · 工作台</h1>
            {actionCount > 0 ? (
              <span className={`ch-nav-badge ${incidents.length > 0 ? "danger" : "warn"}`}>
                {actionCount} 项待处理
              </span>
            ) : setupIncomplete ? (
              <span className="ch-status warn">还差 {3 - completedSteps} 步准备</span>
            ) : setupReady ? (
              <span className="ch-status success">全部畅通</span>
            ) : (
              <span className="ch-status neutral">检查准备状态…</span>
            )}
          </div>
          <p className="ch-muted" style={{ margin: 0 }}>
            {actionCount > 0
              ? `当前有 ${actionCount} 项需要你处理${pipelines.length > 0 ? `，另有 ${pipelines.length} 个需求正在后台推进` : ""}。`
              : setupIncomplete
                ? "完成下方项目准备清单，即可顺畅提交需求、启动开发并部署上线。"
                : pipelines.length > 0
                  ? `有 ${pipelines.length} 个需求正在处理，需要你确认时会在这里提醒。`
                  : "提交需求后，可以在这里跟踪进度并集中处理审批、测试与故障。"}
            {inbox?.captured_at && (
              <span style={{ marginLeft: 8 }}>更新于 <TimeText value={inbox.captured_at} /></span>
            )}
          </p>
        </div>

        <div className="ch-action-with-hint">
          {workerOffline && (
            <span className="ch-worker-pill">
              <span className="ch-worker-pill-dot" />
              Worker 离线，提交将排队
            </span>
          )}
          <div className="ch-btn-group">
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => nav.openSettings("general")}
              title="配置项目默认预算、开发方式与自动部署环境"
            >
              <IconSettings size={13} />
              <span>项目设置</span>
            </button>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={hub.connection === "syncing"}
              onClick={handleRefresh}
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
      </div>

      {hub.inboxError && <ErrorNotice code={hub.inboxError} prefix="读取待办汇总失败" />}

      {setupIncomplete && (
        <section className="ch-onboarding-card" aria-label="项目准备清单">
          <div className="ch-onboarding-head">
            <div className="ch-onboarding-title-row">
              <h2 className="ch-onboarding-title">项目准备清单</h2>
              <span className="ch-code-tag">已完成 {completedSteps} / 3</span>
            </div>
            <span className="ch-muted" style={{ fontSize: 12 }}>
              按顺序完成以下 3 步，即可开启完整研发与部署流程
            </span>
          </div>

          <div className="ch-onboarding-steps">
            {setupSteps.map(step => {
              const isPrimary = !step.done && step.key === firstPendingStepKey;
              return (
                <div key={step.key} className={`ch-onboarding-step ${step.done ? "done" : ""}`}>
                  <div className="ch-onboarding-step-top">
                    <span className="ch-onboarding-step-num" aria-hidden="true">
                      {step.done ? <IconCheck size={12} /> : step.num}
                    </span>
                    <div className="ch-onboarding-step-body">
                      <span className="ch-onboarding-step-name">{step.title}</span>
                      <span className="ch-onboarding-step-desc">
                        {step.pendingCheck ? "正在检查配置状态…" : step.desc}
                      </span>
                    </div>
                  </div>
                  <div className="ch-onboarding-step-foot">
                    <button
                      type="button"
                      className={`ch-btn ch-btn-sm ${isPrimary ? "ch-btn-primary" : ""}`}
                      onClick={step.onAction}
                    >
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

      <PipelineStrip pipelines={pipelines} nav={nav} workerOffline={workerOffline} />

      <section className="ch-section" aria-label="需要你处理的事项">
        <div className="ch-section-head">
          <h2 className="ch-section-title">待办事项</h2>
          {actionCount > 0 && (
            <span className="ch-muted">按优先级排列：线上故障 → 待上线部署 → 缺配置 → 待测试与卡住的任务</span>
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
                  <div className="ch-action-with-hint">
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
                      <button
                        type="button"
                        className="ch-btn"
                        onClick={() => nav.openDeploy(undefined, "environments")}
                      >
                        {hasEnvironment ? "查看发布与环境" : "绑定部署环境"}
                      </button>
                    </div>
                    {workerOffline && (
                      <span className="ch-worker-pill">
                        <span className="ch-worker-pill-dot" />
                        Worker 离线，提交将排队
                      </span>
                    )}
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
