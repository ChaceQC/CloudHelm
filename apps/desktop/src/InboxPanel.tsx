import { useMemo } from "react";
import {
  ApprovalInboxCard, AttentionInboxCard, ConfigNeededInboxCard, HumanTestInboxCard, IncidentInboxCard,
} from "./components/InboxActionCard";
import {
  IconActivity, IconArrowUpRight, IconCheck, IconCheckCircle, IconChevronDown,
  IconChevronRight, IconPlus, IconSearch,
} from "./components/Icons";
import { ActionButton, EmptyState, ErrorNotice, IdChip, StatusBadge } from "./components/Primitives";
import type { AppNavigation } from "./lib/navigation";
import { TASK_STAGE_LABELS } from "./lib/status";
import { useScopedQuery } from "./lib/useScopedQuery";
import { useUxMode } from "./lib/uxMode";
import type { ModelConfigCatalogView, ProjectInbox, RepositoryListView } from "./types";
import type { Hub } from "./useHub";
import "./styles/inbox-create.css";

const PIPELINE_STEPS = ["启动", "开发", "验收", "合入", "发布"] as const;

interface ExpertFocusIds {
  deliveryId?: string | null;
  taskId?: string | null;
  planId?: string | null;
  releaseId?: string | null;
  incidentId?: string | null;
  bindingId?: string | null;
}

function shortBranch(ref?: string | null): string {
  if (!ref) return "main";
  return ref.replace(/^refs\/heads\//, "");
}

function pickExpertFocusIds(inbox: ProjectInbox | null): ExpertFocusIds | null {
  if (!inbox) return null;
  const incident = inbox.incident_actions?.[0];
  if (incident) {
    return {
      incidentId: incident.incident_id,
      deliveryId: incident.delivery_id,
      releaseId: incident.release_id,
      bindingId: incident.binding_id,
    };
  }
  const approval = inbox.pending_approvals?.[0];
  if (approval) {
    return {
      taskId: approval.task_id,
      deliveryId: approval.delivery_id,
      planId: approval.plan_id,
      releaseId: approval.release_id,
      bindingId: approval.binding_id,
    };
  }
  const configItem = inbox.config_needed?.[0];
  if (configItem) {
    return {
      deliveryId: configItem.delivery_id,
      releaseId: configItem.release_id,
      bindingId: configItem.binding_id,
    };
  }
  const humanTest = inbox.human_tests?.[0];
  if (humanTest) {
    return {
      taskId: humanTest.task_id,
      deliveryId: humanTest.delivery_id,
    };
  }
  const attention = inbox.task_attentions?.[0];
  if (attention) {
    return {
      taskId: attention.task_id,
      deliveryId: attention.delivery_id,
    };
  }
  const pipeline = inbox.running_pipelines?.[0];
  if (pipeline) {
    return {
      taskId: pipeline.task_id,
      deliveryId: pipeline.delivery_id,
    };
  }
  return null;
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

  const deletedTaskIds = hub.deletedIdsOf("task");
  const pipelines = (inbox?.running_pipelines ?? []).filter(item => !deletedTaskIds.has(item.task_id));
  const incidents = inbox?.incident_actions ?? [];
  const approvals = inbox?.pending_approvals ?? [];
  const configs = inbox?.config_needed ?? [];
  const attentions = (inbox?.task_attentions ?? []).filter(item => !deletedTaskIds.has(item.task_id));
  const humanTests = (inbox?.human_tests ?? []).filter(item => !deletedTaskIds.has(item.task_id));
  const hiddenActionCount = ((inbox?.task_attentions?.length ?? 0) - attentions.length)
    + ((inbox?.human_tests?.length ?? 0) - humanTests.length);
  const actionCount = Math.max(0, (inbox?.action_required_count ?? 0) - hiddenActionCount);
  const workerOffline = hub.stackHealth?.worker.online === false;

  // 已在待处理列表中出现的任务或交付链，不再重复塞进下方进行中列表
  const actionTaskIds = new Set<string>();
  const actionDeliveryIds = new Set<string>();
  for (const item of incidents) {
    if (item.delivery_id) actionDeliveryIds.add(item.delivery_id);
  }
  for (const item of approvals) {
    if (item.task_id) actionTaskIds.add(item.task_id);
    if (item.delivery_id) actionDeliveryIds.add(item.delivery_id);
  }
  for (const item of configs) {
    if (item.delivery_id) actionDeliveryIds.add(item.delivery_id);
  }
  for (const item of humanTests) {
    actionTaskIds.add(item.task_id);
    if (item.delivery_id) actionDeliveryIds.add(item.delivery_id);
  }
  for (const item of attentions) {
    actionTaskIds.add(item.task_id);
    if (item.delivery_id) actionDeliveryIds.add(item.delivery_id);
  }

  const visiblePipelines = pipelines.filter(
    item => !actionTaskIds.has(item.task_id) && !(item.delivery_id && actionDeliveryIds.has(item.delivery_id)),
  );

  const latestRepo = registeredRepos[0];
  const latestBranch = shortBranch(latestRepo?.target_branch);
  const latestSha = latestRepo?.latest_commit?.slice(0, 7) ?? latestRepo?.latest_commit_summary?.sha?.slice(0, 7);

  const setupSteps = [
    {
      key: "models", num: "1", title: "配置 AI 模型", done: hasModel === true, pendingCheck: hasModel === null,
      desc: hasModel === true
        ? (modelCatalog?.effective_default ? `默认 ${modelCatalog.effective_default.model_name}` : "已启用模型配置")
        : "添加可用模型与密钥",
      actionLabel: hasModel === true ? "管理" : "去配置",
      onAction: () => nav.openSettings("models"),
    },
    {
      key: "source", num: "2", title: "接入代码仓库", done: hasSource === true, pendingCheck: hasSource === null,
      desc: hasSource === true ? `${latestBranch}${latestSha ? ` · ${latestSha}` : ""}` : "导入或新建 Git 仓库",
      actionLabel: hasSource === true ? "管理" : "去接入",
      onAction: () => nav.openSettings("source"),
    },
    {
      key: "environment", num: "3", title: "绑定部署环境", done: hasEnvironment, pendingCheck: false,
      desc: hasEnvironment ? `已绑定 ${envCount} 个环境` : "接入节点并绑定环境",
      actionLabel: hasEnvironment ? "查看" : "去绑定",
      onAction: () => nav.openDeploy(undefined, "environments"),
    },
  ];
  const firstPendingStepKey = setupSteps.find(step => !step.done && !step.pendingCheck)?.key;

  const filteredInbox: ProjectInbox | null = inbox
    ? {
      ...inbox,
      running_pipelines: pipelines,
      task_attentions: attentions,
      human_tests: humanTests,
      action_required_count: actionCount,
    }
    : null;
  const expertIds = isExpert ? pickExpertFocusIds(filteredInbox) : null;
  const hasExpertIds = Boolean(
    expertIds && (
      expertIds.deliveryId || expertIds.taskId || expertIds.planId
      || expertIds.releaseId || expertIds.incidentId || expertIds.bindingId
    ),
  );

  return (
    <div className="ch-single-pane ch-inbox-pane">
      <header className="ch-inbox-header">
        <div className="ch-inbox-header-left">
          <h1 className="ch-inbox-title">{project.name} · 工作台</h1>
          {actionCount > 0 ? (
            <span className={`ch-nav-badge ${incidents.length > 0 ? "danger" : "warn"}`}>{actionCount} 项待处理</span>
          ) : setupIncomplete ? (
            <span className="ch-status warn">待完成 {3 - completedSteps} 项准备</span>
          ) : visiblePipelines.length > 0 ? (
            <span className="ch-status info">{visiblePipelines.length} 项进行中</span>
          ) : (
            <span className="ch-status success">全部畅通</span>
          )}
        </div>

        <div className="ch-action-with-hint">
          {workerOffline && (
            <span className="ch-worker-pill"><span className="ch-worker-pill-dot" />Worker 离线</span>
          )}
          <ActionButton
            size="sm"
            variant="primary"
            disabled={!hub.can("task.command")}
            disabledReason={hub.whyCannot("task.command")}
            onClick={onCreateTask}
          >
            <IconPlus size={13} />
            <span>新建任务</span>
          </ActionButton>
        </div>
      </header>

      {isExpert && (
        <div className="ch-stack-sm">
          <div className="ch-expert-banner">
            <div className="ch-row ch-row-wrap">
              <strong>专家运维视图</strong>
              <span className="ch-code-tag">项目 r{project.revision}</span>
              <span className="ch-code-tag">权限 r{overview.permission_revision}</span>
              <span className="ch-code-tag">游标 #{overview.cursor}</span>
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

          {hasExpertIds && expertIds && (
            <details className="ch-expert-section" open>
              <summary>
                <span>焦点对象编号与技术入口</span>
                <IconChevronDown size={13} />
              </summary>
              <div className="ch-expert-section-body">
                <div className="ch-row ch-row-wrap">
                  {expertIds.deliveryId && <IdChip value={expertIds.deliveryId} label="交付 ID" onClick={() => nav.openDelivery(expertIds.deliveryId!)} />}
                  {expertIds.taskId && <IdChip value={expertIds.taskId} label="任务 ID" onClick={() => nav.openTask(expertIds.taskId!)} />}
                  {expertIds.planId && <IdChip value={expertIds.planId} label="部署计划 ID" onClick={() => nav.openPlan(expertIds.planId!)} />}
                  {expertIds.releaseId && <IdChip value={expertIds.releaseId} label="版本 ID" onClick={() => nav.openRelease(expertIds.releaseId!)} />}
                  {expertIds.incidentId && <IdChip value={expertIds.incidentId} label="故障 ID" onClick={() => nav.openIncident(expertIds.incidentId!)} />}
                  {expertIds.bindingId && <IdChip value={expertIds.bindingId} label="环境绑定 ID" onClick={() => nav.openDeploy(expertIds.bindingId!, "environments")} />}
                </div>
              </div>
            </details>
          )}
        </div>
      )}

      {hub.inboxError && <ErrorNotice code={hub.inboxError} prefix="读取待办汇总失败" />}

      {setupIncomplete && (
        <section className="ch-inbox-group" aria-label="项目准备">
          <div className="ch-inbox-group-head">
            <h2 className="ch-inbox-group-title">项目准备</h2>
            <span className="ch-muted">{completedSteps} / 3 已就绪</span>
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
                      <span className="ch-onboarding-step-desc">{step.pendingCheck ? "检查中…" : step.desc}</span>
                    </div>
                  </div>
                  <div className="ch-onboarding-step-foot">
                    <button type="button" className={`ch-btn ch-btn-xs ${isPrimary ? "ch-btn-primary" : ""}`} onClick={step.onAction}>
                      <span>{step.actionLabel}</span>
                      <IconArrowUpRight size={11} />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </section>
      )}

      {!inbox && !hub.inboxError ? (
        <div className="ch-inbox-group-card">
          <EmptyState title="正在加载工作台…" />
        </div>
      ) : (
        <>
          {actionCount > 0 && (
            <section className="ch-inbox-group" aria-label="待处理">
              <div className="ch-inbox-group-head">
                <h2 className="ch-inbox-group-title">待处理</h2>
                <span className="ch-inbox-group-count">{actionCount}</span>
              </div>
              <div className="ch-inbox-group-card">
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
            </section>
          )}

          {visiblePipelines.length > 0 && (
            <section className="ch-inbox-group" aria-label="进行中">
              <div className="ch-inbox-group-head">
                <h2 className="ch-inbox-group-title">进行中</h2>
                <span className="ch-inbox-group-count">{visiblePipelines.length}</span>
                {workerOffline && (
                  <span className="ch-worker-pill"><span className="ch-worker-pill-dot" />Worker 离线，后台推进等待恢复</span>
                )}
              </div>
              <div className="ch-inbox-group-card">
                {visiblePipelines.map(item => (
                  <div
                    key={item.task_id}
                    className="ch-inbox-pipeline-row"
                    role="button"
                    tabIndex={0}
                    onClick={() => nav.openTask(item.task_id)}
                    onKeyDown={e => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        nav.openTask(item.task_id);
                      }
                    }}
                  >
                    <div className="ch-inbox-pipeline-main">
                      <div className="ch-inbox-pipeline-top">
                        <span className="ch-inbox-pipeline-title" title={item.title}>{item.title}</span>
                        <StatusBadge
                          value={item.stage === "preparing_release" ? "preparing" : "running"}
                          domain="task"
                          label={TASK_STAGE_LABELS[item.stage] ?? item.stage}
                        />
                      </div>
                      {item.progress_summary && (
                        <div className="ch-inbox-pipeline-sub ch-truncate" title={item.progress_summary}>
                          {item.progress_summary}
                        </div>
                      )}
                    </div>

                    <div className="ch-inbox-pipeline-right">
                      <div
                        className="ch-inbox-mini-steps"
                        aria-label={`进度第 ${item.step_index} 步，共 ${PIPELINE_STEPS.length} 步`}
                        title={`第 ${item.step_index}/${PIPELINE_STEPS.length} 步：${PIPELINE_STEPS[Math.min(PIPELINE_STEPS.length, Math.max(1, item.step_index)) - 1]}`}
                      >
                        {PIPELINE_STEPS.map((label, idx) => {
                          const stepNo = idx + 1;
                          const state = stepNo < item.step_index ? "done" : stepNo === item.step_index ? "active" : "pending";
                          return <span key={label} className={`ch-inbox-mini-step ${state}`} />;
                        })}
                      </div>
                      {item.delivery_id && (
                        <button
                          type="button"
                          className="ch-btn ch-btn-xs ch-btn-ghost"
                          onClick={e => {
                            e.stopPropagation();
                            nav.openDelivery(item.delivery_id!);
                          }}
                        >
                          交付链
                        </button>
                      )}
                      <IconChevronRight size={14} className="ch-inbox-row-arrow" />
                    </div>
                  </div>
                ))}
              </div>
            </section>
          )}

          {actionCount === 0 && visiblePipelines.length === 0 && (
            <div className="ch-inbox-group-card">
              <EmptyState
                icon={<IconCheckCircle size={20} />}
                title={setupIncomplete && (hasModel === false || hasSource === false) ? "先完成上方准备" : "暂无待处理事项"}
                description={
                  hasModel === false
                    ? "配置好 AI 模型并接入代码仓库后，就可以开始新建任务。"
                    : hasSource === false
                      ? "接入代码仓库后即可提交新任务。"
                      : "提交新任务后，需要确认或审批的节点会自动出现在这里。"
                }
                action={
                  hasModel === false ? (
                    <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => nav.openSettings("models")}>
                      <span>配置 AI 模型</span>
                      <IconArrowUpRight size={12} />
                    </button>
                  ) : hasSource === false ? (
                    <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => nav.openSettings("source")}>
                      <span>接入代码仓库</span>
                      <IconArrowUpRight size={12} />
                    </button>
                  ) : (
                    <div className="ch-btn-group">
                      <ActionButton size="sm" variant="primary" disabled={!hub.can("task.command")} disabledReason={hub.whyCannot("task.command")} onClick={onCreateTask}>
                        <IconPlus size={12} />
                        <span>新建任务</span>
                      </ActionButton>
                      {!hasEnvironment && (
                        <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDeploy(undefined, "environments")}>
                          绑定部署环境
                        </button>
                      )}
                    </div>
                  )
                }
              />
            </div>
          )}
        </>
      )}
    </div>
  );
}
