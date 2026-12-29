import { useEffect, useState } from "react";
import { codeOf, objectPath, taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { explainCode, INCIDENT_REMEDIATION_STATUS_LABELS } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { useUxMode } from "../lib/uxMode";
import type {
  DeliveryActionHint, DeliveryDeployment, DeliveryProgress as DeliveryProgressData,
  DeliveryStep, Deployment, Task,
} from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import {
  createAiFixTaskForValidationFailure,
  describeWorkflowBadges,
  getReleaseCheckOperationId,
  retryReleaseValidation,
  useRegisterFlowRuntime,
} from "./flow-launcher";
import { IconArrowUpRight, IconChevronDown, IconPlay, IconRefresh, IconSparkles } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge } from "./Primitives";

export type DeliveryProgressView = DeliveryProgressData;

type StageTone = "done" | "active" | "warn" | "danger" | "pending" | "skipped";
interface StageNodeView { key: string; title: string; tone: StageTone; desc: string }

const ORIGIN_LABELS: Record<DeliveryProgressData["origin"], string> = {
  requirement: "需求开发",
  adoption: "部署方案采纳",
  deployment_rework: "部署失败返工",
  incident_repair: "线上故障修复",
  source_revision: "已有源码提交",
  release: "已有版本重部署",
};

const STEP_NAMES: Record<DeliveryStep["kind"], string> = {
  task: "需求开发",
  agent_run: "Agent 开发",
  autopilot: "自动推进",
  merge: "验收合入",
  git_push: "推送代码",
  build: "镜像构建",
  final_check: "正式验收",
  release_check: "发布验证",
  release: "发布版本",
  deployment_plan: "部署计划",
  deployment: "部署上线",
  monitoring: "运行监测",
};

const INPUT_NAMES: Record<string, string> = {
  parameter: "参数",
  secret_env: "密钥变量",
  secret_file: "机密文件",
  config_file: "配置文件",
};

const STATE_LABELS: Record<string, string> = {
  created: "已生成",
  planned: "已生成",
  approval_pending: "待批准",
  config_needed: "待补配置",
  rejected: "未通过",
  waiting_external: "等待结果",
  waiting_user: "等待处理",
  pending_first_sample: "等待首轮样本",
  gap: "监测缺口",
};

function getStepStateLabel(step: DeliveryStep): string | undefined {
  if (step.kind === "monitoring") {
    if (step.state === "passed") return "观察通过";
    if (step.state === "failed") return "观察未通过";
    if (step.state === "gap") return "监测缺口";
  }
  if (step.kind === "release_check") {
    if (step.state === "failed") return "验证未通过";
    if (step.state === "revoked") return "已撤销";
  }
  return STATE_LABELS[step.state];
}

const MONITORING_LABELS: Record<NonNullable<DeliveryDeployment["monitoring_status"]>, string> = {
  disabled: "未启用监测",
  pending_first_sample: "等待首轮样本",
  passed: "运行正常",
  failed: "探测异常",
  gap: "存在监测缺口",
};

function buildDeliveryStages(delivery: DeliveryProgressData): StageNodeView[] {
  const actions = delivery.actions ?? [];
  const hasHumanTestAction = actions.some(a => a.action === "submit_human_test");
  const hasHandoff = actions.some(a => a.action === "open_handoff");
  const deps = delivery.deployments ?? [];
  const hasActiveIncident = (delivery.related ?? []).some(r => r.incident_state && r.incident_state !== "closed" && r.incident_state !== "resolved");

  // 1. 需求开发
  let devTone: StageTone = "pending";
  let devDesc = "尚未开始";
  if (delivery.origin === "source_revision" || delivery.origin === "release") {
    devTone = "done";
    devDesc = delivery.origin === "release" ? "复用已有版本" : "基于已有提交";
  } else if (delivery.task_state === "completed" || delivery.merge_state === "merged" || delivery.release_id) {
    devTone = "done";
    devDesc = "开发已完成";
  } else if (delivery.task_state === "failed" || delivery.task_state === "cancelled") {
    devTone = "danger";
    devDesc = delivery.task_state === "cancelled" ? "任务已取消" : "开发受阻";
  } else if (delivery.task_state === "paused" || delivery.task_state === "waiting_input" || hasHandoff) {
    devTone = "warn";
    devDesc = hasHandoff ? "等待人工接管处理" : "等待你的输入或恢复";
  } else if (delivery.task_state === "active" || delivery.task_id) {
    devTone = "active";
    devDesc = "Agent 正在开发中";
  }

  // 2. 验收合入
  let mergeTone: StageTone = "pending";
  let mergeDesc = "待开发完成";
  if (delivery.merge_state === "merged" || delivery.release_id) {
    mergeTone = "done";
    mergeDesc = "已通过验收并合入";
  } else if (delivery.merge_state === "conflict" || delivery.final_check?.state === "failed") {
    mergeTone = "danger";
    mergeDesc = delivery.merge_state === "conflict" ? "存在合并冲突" : "正式验收未通过";
  } else if (delivery.merge_state || delivery.final_check || delivery.build_step) {
    mergeTone = "active";
    mergeDesc = "构建、验收或合入推进中";
  }

  // 3. 预览人测
  let testTone: StageTone = "pending";
  let testDesc = "待验收后确认";
  if (hasHumanTestAction) {
    testTone = "warn";
    testDesc = "等待预览并提交人测结论";
  } else if (delivery.release_id || deps.length > 0 || delivery.task_state === "completed") {
    testTone = "done";
    testDesc = delivery.human_test_session_id ? "已完成人工测试" : "无需或已完成人测";
  } else if (delivery.human_test_session_id) {
    testTone = "active";
    testDesc = "预览环境准备或测试中";
  }

  // 4. 准备上线
  let deployTone: StageTone = "pending";
  let deployDesc = delivery.binding_ids.length > 0 ? "待生成发布版本" : "未配置部署目标";
  const releaseCheckFailed = delivery.release_check?.state === "failed";
  const releaseCheckRevoked = delivery.release_check?.state === "revoked";
  const allSucceeded = deps.length > 0 && deps.every(d => d.state === "succeeded");
  const anyDeployFailed = delivery.release_valid === false
    || releaseCheckFailed
    || deps.some(d => d.state === "failed_known" || d.state === "partially_applied" || d.state === "rejected");
  const anyNeedsUser = releaseCheckRevoked || deps.some(d => d.state === "config_needed" || d.state === "approval_pending" || d.state === "needs_reconciliation");
  const anyRunning = deps.some(d => d.state === "awaiting_remote_agent" || d.state === "execution_registered" || d.state === "cancel_requested" || d.state === "closeout_pending");

  if (allSucceeded) {
    deployTone = "done";
    deployDesc = `已成功部署 ${deps.length} 个环境`;
  } else if (anyDeployFailed) {
    deployTone = "danger";
    deployDesc = delivery.release_valid === false
      ? "发布版本已失效"
      : releaseCheckFailed
        ? "发布验证未通过"
        : "部署执行未通过";
  } else if (anyNeedsUser) {
    deployTone = "warn";
    const needCfg = deps.some(d => d.state === "config_needed");
    const needReconcile = deps.some(d => d.state === "needs_reconciliation");
    deployDesc = releaseCheckRevoked
      ? "发布验证已撤销，需重新验证"
      : needCfg
        ? "需补充环境运行配置"
        : needReconcile
          ? "部署结果待核对"
          : "等待批准部署上线";
  } else if (anyRunning || delivery.release_check || delivery.release_id) {
    deployTone = "active";
    deployDesc = anyRunning
      ? "正在部署到目标环境"
      : delivery.release_id
        ? "已打包版本，准备上线"
        : "正在执行发布验证";
  }

  // 5. 运行监测
  let monTone: StageTone = "pending";
  let monDesc = "上线后开始监测";
  const monStatuses = deps.map(d => d.monitoring_status).filter(Boolean);
  if (hasActiveIncident || monStatuses.includes("failed")) {
    monTone = "danger";
    monDesc = hasActiveIncident ? "检测到线上故障待处理" : "上线健康探测异常";
  } else if (monStatuses.includes("gap")) {
    monTone = "warn";
    monDesc = "监测存在采样缺口";
  } else if (monStatuses.includes("passed")) {
    monTone = "done";
    monDesc = "线上探针运行健康";
  } else if (monStatuses.includes("pending_first_sample") || allSucceeded) {
    monTone = allSucceeded ? "active" : "pending";
    monDesc = monStatuses.includes("pending_first_sample") ? "等待首轮健康样本" : "已上线";
  }

  const rawWorkflowStages = Array.isArray(delivery.workflow_stages) && delivery.workflow_stages.length > 0
    ? delivery.workflow_stages
    : null;
  const workflow = delivery.workflow ?? null;

  // 若无裁剪信息或包含完整开发+验收+合入+发布+部署流程，保持标准五阶段呈现
  const isFullStandardStages = !rawWorkflowStages || (
    rawWorkflowStages.includes("develop")
    && rawWorkflowStages.includes("verify")
    && rawWorkflowStages.includes("merge")
    && rawWorkflowStages.includes("release")
    && rawWorkflowStages.includes("deploy")
  );

  if (isFullStandardStages) {
    return [
      { key: "dev", title: "1. 需求开发", tone: devTone, desc: devDesc },
      { key: "merge", title: "2. 验收合入", tone: mergeTone, desc: mergeDesc },
      { key: "test", title: "3. 预览人测", tone: testTone, desc: testDesc },
      { key: "deploy", title: "4. 准备上线", tone: deployTone, desc: deployDesc },
      { key: "monitor", title: "5. 运行监测", tone: monTone, desc: monDesc },
    ];
  }

  // 根据 workflow_stages 动态构建阶段，不把未勾选的阶段标成等待或报错
  const stageSet = new Set(rawWorkflowStages);
  const dynamicNodes: Array<{ key: string; label: string; tone: StageTone; desc: string }> = [];

  if (stageSet.has("develop")) {
    dynamicNodes.push({ key: "dev", label: "需求开发", tone: devTone, desc: devDesc });
    if (workflow?.after_code === "keep_candidate") {
      const keepTone: StageTone = delivery.task_state === "completed"
        ? "done"
        : delivery.task_state === "failed" || delivery.task_state === "cancelled"
          ? "danger"
          : "active";
      dynamicNodes.push({
        key: "candidate",
        label: "保留候选改动",
        tone: keepTone,
        desc: delivery.task_state === "completed" ? "已保留候选并完成任务" : "冻结候选等待审阅，跳过合入与发布",
      });
    }
  }

  if (stageSet.has("verify") && stageSet.has("merge")) {
    dynamicNodes.push({ key: "merge", label: "验收合入", tone: mergeTone, desc: mergeDesc });
    if (hasHumanTestAction || delivery.human_test_session_id) {
      dynamicNodes.push({ key: "test", label: "预览人测", tone: testTone, desc: testDesc });
    }
  } else if (stageSet.has("merge")) {
    const codeMergeTone: StageTone = delivery.merge_state === "merged" || delivery.task_state === "completed"
      ? "done"
      : delivery.merge_state === "conflict"
        ? "danger"
        : delivery.merge_state
          ? "active"
          : "pending";
    const codeMergeDesc = delivery.merge_state === "merged" || delivery.task_state === "completed"
      ? "已跳过镜像构建并直接合入"
      : delivery.merge_state === "conflict"
        ? "存在合并冲突"
        : delivery.merge_state
          ? "正在直接合入目标分支"
          : "开发完成后直接合入分支";
    dynamicNodes.push({ key: "merge", label: "直接合入", tone: codeMergeTone, desc: codeMergeDesc });
  } else if (stageSet.has("verify")) {
    const srcVerifyFailed = delivery.build_step?.state === "failed"
      || delivery.final_check?.state === "failed";
    const srcVerifyDone = Boolean(delivery.release_id)
      || delivery.release_check?.state === "succeeded"
      || (delivery.build_step?.state === "succeeded" && delivery.final_check?.state !== "failed");
    const srcVerifyTone: StageTone = srcVerifyDone
      ? "done"
      : srcVerifyFailed
        ? "danger"
        : delivery.build_step || delivery.build_operation_id || delivery.final_check
          ? "active"
          : "pending";
    const srcVerifyDesc = srcVerifyDone
      ? "源码构建与检查已通过"
      : srcVerifyFailed
        ? "构建或验收未通过"
        : "正在基于所选提交构建并检查";
    dynamicNodes.push({ key: "verify", label: "构建与验收", tone: srcVerifyTone, desc: srcVerifyDesc });
  }

  if (stageSet.has("release")) {
    if (stageSet.has("deploy")) {
      if (delivery.origin === "release") {
        dynamicNodes.push({
          key: "release",
          label: "选用版本",
          tone: delivery.release_valid === false ? "danger" : "done",
          desc: delivery.release_valid === false ? "所选版本已失效" : "复用版本库中已打包版本",
        });
      }
      dynamicNodes.push({ key: "deploy", label: "准备上线", tone: deployTone, desc: deployDesc });
      dynamicNodes.push({ key: "monitor", label: "运行监测", tone: monTone, desc: monDesc });
    } else {
      const packTone: StageTone = delivery.release_valid === false || releaseCheckFailed
        ? "danger"
        : releaseCheckRevoked
          ? "warn"
          : delivery.release_id
            ? "done"
            : delivery.release_check
              ? "active"
              : "pending";
      const packDesc = delivery.release_valid === false
        ? "发布版本已失效"
        : releaseCheckFailed
          ? "发布验证未通过"
          : releaseCheckRevoked
            ? "发布验证已撤销，需重新验证"
            : delivery.release_id
              ? "已打包到版本库（不部署）"
              : delivery.release_check
                ? "正在执行发布验证"
                : "通过发布验证后打包版本";
      dynamicNodes.push({ key: "release", label: "打包版本", tone: packTone, desc: packDesc });
    }
  }

  return dynamicNodes.map((node, idx) => ({
    key: node.key,
    title: `${idx + 1}. ${node.label}`,
    tone: node.tone,
    desc: node.desc,
  }));
}

function StepDetails({ reason_code: code, resume_by: next }: { reason_code?: string | null; resume_by?: string | null }) {
  const reason = code ? explainCode(code).title : null;
  return (
    <>
      {reason && reason !== code && code !== "deployment_manual_approval_required" && <span>{reason}</span>}
      {next && <span title={code ?? undefined}>下一步 · {next}</span>}
      {code && !next && reason === code && <span className="ch-code-tag">{code}</span>}
    </>
  );
}

function StepRow({
  title, step, operationId, onInspectOperation,
}: {
  title: string;
  step?: DeliveryStep | null;
  operationId?: string | null;
  onInspectOperation?: (opId: string) => void;
}) {
  if (!step && !operationId) return null;
  const opId = operationId || getReleaseCheckOperationId(step) || null;
  const isFailedStep = step?.state === "failed" || step?.state === "revoked";
  const explained = step?.reason_code ? explainCode(step.reason_code) : null;
  return (
    <div className="ch-card-subtle" style={{ gap: 6 }}>
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div className="ch-row ch-row-wrap">
          <strong style={{ fontSize: 13 }}>{title}</strong>
          {step && <StatusBadge value={step.state} label={getStepStateLabel(step)} />}
        </div>
        {opId && onInspectOperation && (
          <button
            type="button"
            className={`ch-btn ch-btn-sm${isFailedStep ? " ch-btn-primary" : ""}`}
            onClick={() => onInspectOperation(opId)}
          >
            {isFailedStep ? "查看失败原因" : "查看原操作"}
          </button>
        )}
      </div>
      {step && (step.reason_code || step.resume_by) && (
        <div className="ch-muted ch-row ch-row-wrap" style={{ fontSize: 12 }}>
          <StepDetails reason_code={step.reason_code} resume_by={step.resume_by} />
        </div>
      )}
      {isFailedStep && explained?.description && (
        <div className="ch-muted" style={{ fontSize: 12 }}>
          {explained.description}
        </div>
      )}
    </div>
  );
}

export function DeliveryProgress({
  hub, delivery, nav, mode = "inline", onRefresh, onCloseDrawer,
}: {
  hub: Hub;
  delivery: DeliveryProgressData;
  nav: AppNavigation;
  mode?: "inline" | "drawer";
  onRefresh?: () => void;
  onCloseDrawer?: () => void;
}) {
  useRegisterFlowRuntime(hub, nav);
  const { isExpert } = useUxMode();
  const controlAction = useCommandAction(hub);
  const [confirmCancelTask, setConfirmCancelTask] = useState<string | null>(null);
  const [cancelTaskReason, setCancelTaskReason] = useState("");
  const [confirmCancelDeploy, setConfirmCancelDeploy] = useState<{ operationId: string; planId: string; envLabel: string } | null>(null);
  const [localError, setLocalError] = useState("");
  const [recoveryBusy, setRecoveryBusy] = useState<"retry" | "ai_fix" | null>(null);
  const [recoveryError, setRecoveryError] = useState("");
  const [recoveryNotice, setRecoveryNotice] = useState("");

  const { last_completed: last, current, final_result: result, release_id: releaseId } = delivery;
  const releaseCheckOpIdForEffect = getReleaseCheckOperationId(delivery.release_check);

  useEffect(() => {
    setRecoveryError("");
    setRecoveryNotice("");
  }, [delivery.delivery_id, releaseCheckOpIdForEffect]);
  const step = current ?? result;
  const config = delivery.configuration;
  const envNameMap = new Map(hub.environments.map(env => [env.binding_id, env.environment_id]));
  const targets = new Map(delivery.deployments.map(target => [target.binding_id, target]));
  const actionHints = delivery.actions ?? [];
  const relatedItems = delivery.related ?? [];
  const stages = buildDeliveryStages(delivery);
  const workflowBadges = describeWorkflowBadges(delivery.workflow);
  const isPackOnlyNoDeploy = Array.isArray(delivery.workflow_stages)
    && delivery.workflow_stages.includes("release")
    && !delivery.workflow_stages.includes("deploy")
    && !workflowBadges.includes("只打包不部署");

  const refreshAfterAction = () => {
    onRefresh?.();
    void hub.refresh(undefined, undefined, { silent: true });
    void hub.refreshInbox();
  };

  const runTaskToggle = async (taskId: string, verb: "pause" | "resume") => {
    setLocalError("");
    controlAction.clearError();
    const lockKey = `delivery:${delivery.delivery_id}:task:${verb}`;
    try {
      const latest = await hub.query<Task>(taskPath(taskId));
      const outcome = await controlAction.run(`${taskPath(taskId)}/${verb}`, {
        expected_version: latest.version,
        expected_control_revision: latest.control_revision,
        expected_input_validity_revision: latest.input_validity_revision,
      }, "POST", { lockKey, actionKey: lockKey });
      if (outcome.ok) refreshAfterAction();
    } catch (reason) {
      setLocalError(codeOf(reason));
    }
  };

  const runCancelTask = async () => {
    if (!confirmCancelTask) return;
    setLocalError("");
    controlAction.clearError();
    const lockKey = `delivery:${delivery.delivery_id}:task:cancel`;
    try {
      const latest = await hub.query<Task>(taskPath(confirmCancelTask));
      const outcome = await controlAction.run(`${taskPath(confirmCancelTask)}/cancel`, {
        expected_version: latest.version,
        expected_control_revision: latest.control_revision,
        cancel_reason: cancelTaskReason.trim() || "用户在交付进度中停止任务",
      }, "POST", { lockKey, actionKey: lockKey });
      if (outcome.ok) {
        setConfirmCancelTask(null);
        setCancelTaskReason("");
        refreshAfterAction();
      }
    } catch (reason) {
      setLocalError(codeOf(reason));
    }
  };

  const runCancelDeployment = async () => {
    if (!confirmCancelDeploy) return;
    setLocalError("");
    controlAction.clearError();
    const { operationId, planId } = confirmCancelDeploy;
    const lockKey = `delivery:${delivery.delivery_id}:deploy:cancel:${operationId}`;
    try {
      const detail = await hub.query<Deployment>(objectPath(delivery.project_id, "deployment-plans", planId));
      if (detail.control_revision == null) {
        setLocalError("当前部署还没有可取消的控制版本，请刷新后重试");
        return;
      }
      const route = `${objectPath(delivery.project_id, "deployment-operations", operationId)}/cancel`;
      const outcome = await controlAction.run(route, {
        plan_digest: detail.plan.digest,
        expected_control_revision: detail.control_revision,
      }, "POST", { lockKey, actionKey: lockKey });
      if (outcome.ok) {
        setConfirmCancelDeploy(null);
        refreshAfterAction();
      }
    } catch (reason) {
      setLocalError(codeOf(reason));
    }
  };

  const handleActionHint = (hint: DeliveryActionHint) => {
    setLocalError("");
    controlAction.clearError();
    switch (hint.action) {
      case "pause_task": void runTaskToggle(hint.target_id, "pause"); return;
      case "resume_task": void runTaskToggle(hint.target_id, "resume"); return;
      case "cancel_task": setCancelTaskReason(""); setConfirmCancelTask(hint.target_id); return;
      case "cancel_deployment": {
        const dep = delivery.deployments.find(d => d.operation_id === hint.target_id);
        if (dep?.plan_id) {
          const envLabel = dep.environment_id || envNameMap.get(dep.binding_id) || dep.binding_id;
          setConfirmCancelDeploy({ operationId: hint.target_id, planId: dep.plan_id, envLabel });
        } else {
          nav.openOperation({ kind: "deployment", operationId: hint.target_id, autoQuery: true });
        }
        return;
      }
      case "approve_plan": nav.openPlan(hint.target_id); return;
      case "fill_config": {
        const bid = hint.binding_id ?? delivery.binding_ids[0];
        if (!bid) return;
        const relId = hint.release_id ?? delivery.release_id ?? undefined;
        if (nav.openConfigureEnvironment) nav.openConfigureEnvironment(bid, relId, delivery.delivery_id);
        else nav.openDeploy(bid, "environments");
        onCloseDrawer?.();
        return;
      }
      case "submit_human_test": {
        const tid = delivery.task_id ?? hint.target_id;
        if (tid) { nav.openTask(tid, "human_test"); onCloseDrawer?.(); }
        return;
      }
      case "open_handoff": {
        if (delivery.task_id) { nav.openTask(delivery.task_id, "agent"); onCloseDrawer?.(); }
        return;
      }
      case "inspect_operation": nav.openOperation({ operationId: hint.target_id, autoQuery: true }); return;
      case "open_incident": nav.openIncident(hint.target_id); onCloseDrawer?.(); return;
    }
  };

  const openConfigForEnv = (bindingId: string) => {
    if (nav.openConfigureEnvironment) nav.openConfigureEnvironment(bindingId, releaseId ?? undefined, delivery.delivery_id);
    else nav.openDeploy(bindingId, "environments");
    onCloseDrawer?.();
  };

  const actionError = localError || controlAction.error;
  const cancelingTask = controlAction.isRunning(`delivery:${delivery.delivery_id}:task:cancel`);
  const cancelingDeploy = confirmCancelDeploy
    ? controlAction.isRunning(`delivery:${delivery.delivery_id}:deploy:cancel:${confirmCancelDeploy.operationId}`)
    : false;
  const hasStepsDetail = Boolean(delivery.build_operation_id || delivery.build_step || delivery.final_check || delivery.release_check);
  const releaseCheck = delivery.release_check;
  const releaseCheckFailed = releaseCheck?.state === "failed" || releaseCheck?.state === "revoked";
  const releaseCheckOpId = releaseCheckOpIdForEffect;
  const releaseCheckExplained = releaseCheckFailed
    ? explainCode(releaseCheck?.reason_code || (releaseCheck?.state === "revoked" ? "release_validation_revoked" : "release_validation_failed"))
    : null;

  const handleRetryReleaseValidation = async () => {
    if (recoveryBusy) return;
    setRecoveryBusy("retry");
    setRecoveryError("");
    setRecoveryNotice("");
    try {
      const res = await retryReleaseValidation({
        hub,
        projectId: delivery.project_id,
        releaseCheckOpId,
        delivery,
      });
      if (res.ok) {
        setRecoveryNotice("已重新发起发布验证");
        refreshAfterAction();
      } else if (res.error) {
        setRecoveryError(res.error);
      }
    } finally {
      setRecoveryBusy(null);
    }
  };

  const handleAiFixReleaseValidation = async () => {
    if (recoveryBusy) return;
    setRecoveryBusy("ai_fix");
    setRecoveryError("");
    setRecoveryNotice("");
    try {
      const res = await createAiFixTaskForValidationFailure({
        hub,
        projectId: delivery.project_id,
        taskId: delivery.task_id,
        releaseCheckOpId,
        delivery,
      });
      if (res.ok && res.taskId) {
        nav.openTask(res.taskId);
        onCloseDrawer?.();
      } else if (res.error) {
        setRecoveryError(res.error);
      }
    } finally {
      setRecoveryBusy(null);
    }
  };

  return (
    <section className={mode === "drawer" ? "ch-form-stack" : "ch-card"} aria-label="交付进度">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div className="ch-row ch-row-wrap">
          <h3 className="ch-section-title">交付进度</h3>
          <span className="ch-code-tag">{ORIGIN_LABELS[delivery.origin] ?? delivery.origin}</span>
          {workflowBadges.map(badge => (
            <span key={badge} className="ch-flow-badge">{badge}</span>
          ))}
          {isPackOnlyNoDeploy && (
            <span className="ch-flow-badge">只打包不部署</span>
          )}
          {isExpert && (
            <IdChip
              value={delivery.delivery_id}
              label="交付 ID"
              onClick={mode === "inline" ? () => nav.openDelivery(delivery.delivery_id) : undefined}
            />
          )}
        </div>
        <div className="ch-btn-group">
          {last && last.kind !== result?.kind && (
            <span className="ch-muted" style={{ fontSize: 12 }}>最近完成 · {STEP_NAMES[last.kind] ?? last.kind}</span>
          )}
          {mode === "inline" && (
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openDelivery(delivery.delivery_id)}>
              <span>完整交付详情</span>
              <IconArrowUpRight size={12} />
            </button>
          )}
          {mode === "drawer" && onRefresh && (
            <button type="button" className="ch-btn ch-btn-sm" onClick={onRefresh}>
              <IconRefresh size={12} />
              <span>刷新</span>
            </button>
          )}
        </div>
      </div>

      {/* 五段式阶段进度条 */}
      <div className="ch-stage-track" aria-label="交付五阶段进度">
        {stages.map(node => (
          <div key={node.key} className={`ch-stage-node ${node.tone}`}>
            <div className="ch-stage-node-head">
              <span className="ch-stage-node-dot" aria-hidden="true" />
              <span>{node.title}</span>
            </div>
            <div className="ch-stage-node-desc">{node.desc}</div>
          </div>
        ))}
      </div>

      {step && (
        <div className="ch-card-subtle" style={{ gap: 6 }}>
          <div className="ch-row ch-row-wrap">
            <strong>{current ? "当前阶段" : "最终结果"} · {STEP_NAMES[step.kind] ?? step.kind}</strong>
            <StatusBadge value={step.state} label={getStepStateLabel(step)} />
            <StepDetails reason_code={step.reason_code} resume_by={step.resume_by} />
            {result?.kind === "task" && result.state === "completed" && <span>如需发布，请手动发起。</span>}
            {result?.kind === "release" && <span>本次未选择部署环境。</span>}
          </div>
        </div>
      )}

      {releaseCheckFailed && releaseCheckExplained && (
        <Callout
          tone={releaseCheck?.state === "revoked" ? "warn" : "danger"}
          title={`发布验证：${releaseCheckExplained.title}`}
        >
          <div className="ch-stack-xs">
            <div>
              {releaseCheckExplained.description ?? releaseCheckExplained.hint ?? "发布验证未通过，请查看失败原因并修复后重试。"}
            </div>
            <div className="ch-btn-group">
              <ActionButton
                type="button"
                size="sm"
                variant="primary"
                disabled={Boolean(recoveryBusy) || !hub.can("project.manage")}
                disabledReason={hub.whyCannot("project.manage")}
                onClick={() => { void handleRetryReleaseValidation(); }}
              >
                <IconRefresh size={12} />
                <span>{recoveryBusy === "retry" ? "正在重试…" : "重试发布验证"}</span>
              </ActionButton>
              <ActionButton
                type="button"
                size="sm"
                disabled={Boolean(recoveryBusy) || !hub.can("task.command")}
                disabledReason={hub.whyCannot("task.command")}
                onClick={() => { void handleAiFixReleaseValidation(); }}
              >
                <IconSparkles size={12} />
                <span>{recoveryBusy === "ai_fix" ? "正在创建修复任务…" : "交给 AI 修复"}</span>
              </ActionButton>
              {releaseCheckOpId && (
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  onClick={() => nav.openOperation({ kind: "release_check", operationId: releaseCheckOpId, autoQuery: true })}
                >
                  查看失败原因
                </button>
              )}
            </div>
            {recoveryNotice && (
              <div role="status" style={{ fontSize: 12, color: "var(--success-fg)" }}>
                {recoveryNotice}
              </div>
            )}
            {recoveryError && <ErrorNotice code={recoveryError} prefix="操作未完成" />}
          </div>
        </Callout>
      )}

      {delivery.release_valid === false && (
        <Callout tone="danger" title="该交付关联的发布版本已失效或撤销">
          {(delivery.release_invalid_reasons ?? []).length > 0
            ? `原因：${delivery.release_invalid_reasons!.join("、")}`
            : "不能继续使用此版本部署，请重新生成有效版本。"}
        </Callout>
      )}

      {actionError && <ErrorNotice code={actionError} prefix="交付控制操作失败" />}

      {actionHints.length > 0 && (
        <div className="ch-btn-group" style={{ flexWrap: "wrap" }}>
          {actionHints.map(hint => {
            const isDanger = hint.action === "cancel_task" || hint.action === "cancel_deployment";
            const isPrimary = hint.action === "approve_plan"
              || hint.action === "fill_config"
              || hint.action === "resume_task"
              || hint.action === "submit_human_test";
            const isWriteAction = hint.action === "pause_task" || hint.action === "resume_task" || isDanger;
            const disabled = hint.allowed === false || (isWriteAction && !hub.writable) || controlAction.running;
            const disabledReason = hint.allowed === false
              ? (hint.reason_code ? explainCode(hint.reason_code).title : "当前账号无权执行此操作")
              : isWriteAction ? hub.whyCannot() : undefined;
            return (
              <ActionButton
                key={`${hint.action}:${hint.target_id}`}
                size="sm"
                variant={isDanger ? "danger" : isPrimary ? "primary" : "default"}
                disabled={disabled}
                disabledReason={disabledReason}
                onClick={() => handleActionHint(hint)}
              >
                {hint.action === "resume_task" && <IconPlay size={11} />}
                <span>{hint.label}</span>
              </ActionButton>
            );
          })}
        </div>
      )}

      {/* 目标环境部署列表 */}
      {delivery.binding_ids.length > 0 && (
        <div className="ch-stack-sm">
          {mode === "drawer" && <h4 className="ch-section-title" style={{ fontSize: 13 }}>目标环境部署 ({delivery.binding_ids.length})</h4>}
          {delivery.binding_ids.map((id, index) => {
            const target = targets.get(id);
            const planId = target?.plan_id;
            const opId = target?.operation_id;
            const state = target?.state;
            const envLabel = target?.environment_id || envNameMap.get(id) || shortenId(id, 14, 4);
            const monStatus = target?.monitoring_status ?? null;
            const monReason = target?.monitoring_reason ? explainCode(target.monitoring_reason) : null;
            const requiredProbes = target?.required_probes ?? 0;
            const passedProbes = target?.passed_probes ?? 0;
            return (
              <div key={id} className="ch-card-subtle" style={{ gap: 6 }}>
                <div className="ch-row ch-row-wrap">
                  <button type="button" className="ch-btn ch-btn-sm" onClick={() => { nav.openDeploy(id, "environments"); onCloseDrawer?.(); }}>
                    {index + 1}. {envLabel}
                  </button>
                  {state
                    ? <StatusBadge value={state} domain="deployment" label={STATE_LABELS[state]} />
                    : <span className="ch-muted">{releaseId ? "尚未生成计划" : "尚未发布"}</span>}
                  {monStatus && monStatus !== "disabled" && (
                    <StatusBadge
                      value={monStatus}
                      label={requiredProbes > 0 ? `${MONITORING_LABELS[monStatus]}（${passedProbes}/${requiredProbes} 探针）` : MONITORING_LABELS[monStatus]}
                    />
                  )}
                  {target && <StepDetails reason_code={target.reason_code} resume_by={target.resume_by} />}
                  {state === "config_needed" && (
                    <button type="button" className="ch-btn ch-btn-sm ch-btn-primary" onClick={() => openConfigForEnv(id)}>
                      去补充配置
                    </button>
                  )}
                  {planId && (
                    <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(planId)}>
                      查看计划
                    </button>
                  )}
                  {isExpert && opId && (
                    <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openOperation({ kind: "deployment", operationId: opId, autoQuery: true })}>
                      查看原操作
                    </button>
                  )}
                </div>
                {monStatus && monStatus !== "disabled" && monStatus !== "passed" && monReason && (
                  <div className="ch-muted" style={{ fontSize: 12 }} title={target?.monitoring_reason ?? undefined}>
                    监测说明：{monReason.title}{monReason.hint ? `（${monReason.hint}）` : ""}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {/* 关联故障与后续处置 */}
      {relatedItems.length > 0 && (
        <div className="ch-stack-sm">
          <h4 className="ch-section-title" style={{ fontSize: 13 }}>关联故障与后续处置 ({relatedItems.length})</h4>
          {relatedItems.map((rel, idx) => (
            <div key={`${rel.binding_id}:${rel.incident_id ?? idx}:${rel.repair_delivery_id ?? ""}`} className="ch-card-subtle" style={{ gap: 6 }}>
              <div className="ch-row ch-row-wrap">
                <span className="ch-mono" style={{ fontSize: 12, fontWeight: 600 }}>
                  {envNameMap.get(rel.binding_id) || shortenId(rel.binding_id, 12, 4)}
                </span>
                {rel.incident_state && <StatusBadge value={rel.incident_state} domain="incident" />}
                {rel.remediation_status && (
                  <span className="ch-code-tag">
                    {INCIDENT_REMEDIATION_STATUS_LABELS[rel.remediation_status] ?? rel.remediation_status}
                  </span>
                )}
                {rel.incident_id && (
                  <button type="button" className="ch-btn ch-btn-xs" onClick={() => { nav.openIncident(rel.incident_id!); onCloseDrawer?.(); }}>
                    查看故障
                  </button>
                )}
                {rel.repair_task_id && (
                  <button type="button" className="ch-btn ch-btn-xs" onClick={() => { nav.openTask(rel.repair_task_id!); onCloseDrawer?.(); }}>
                    查看修复任务
                  </button>
                )}
              </div>
              {isExpert && (
                <div className="ch-row ch-row-wrap">
                  {rel.restart_operation_id && (
                    <IdChip value={rel.restart_operation_id} label="重启操作" onClick={() => nav.openOperation({ operationId: rel.restart_operation_id!, autoQuery: true })} />
                  )}
                  {rel.rollback_plan_id && (
                    <IdChip value={rel.rollback_plan_id} label="回滚计划" onClick={() => nav.openPlan(rel.rollback_plan_id!)} />
                  )}
                  {rel.repair_delivery_id && (
                    <IdChip value={rel.repair_delivery_id} label="修复交付" onClick={() => nav.openDelivery(rel.repair_delivery_id!)} />
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}

      {/* 底层明细（日常模式默认折叠，专家模式默认展开） */}
      <details className="ch-expert-section" open={isExpert}>
        <summary>
          <span>展开底层明细（对象编号、构建验收操作与运行配置）</span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-expert-section-body">
          <KeyValueGrid
            items={[
              { label: "交付 ID", value: <IdChip value={delivery.delivery_id} /> },
              { label: "目标分支", value: <span className="ch-code-inline">{delivery.target_branch.replace(/^refs\/heads\//, "")}</span> },
              { label: "起始提交", value: <IdChip value={delivery.source_commit} /> },
              ...(delivery.source_revision_id ? [{ label: "源码版本", value: <IdChip value={delivery.source_revision_id} /> }] : []),
              ...(delivery.parent_delivery_id ? [{ label: "上级交付", value: <IdChip value={delivery.parent_delivery_id} onClick={() => nav.openDelivery(delivery.parent_delivery_id!)} /> }] : []),
              ...(delivery.task_id ? [{
                label: "开发任务",
                value: (
                  <span className="ch-row ch-row-wrap" style={{ gap: 6 }}>
                    <IdChip value={delivery.task_id} onClick={() => { nav.openTask(delivery.task_id!); onCloseDrawer?.(); }} />
                    {delivery.task_state && <StatusBadge value={delivery.task_state} domain="task" />}
                  </span>
                ),
              }] : []),
              ...(delivery.merge_entry_id ? [{
                label: "合并队列",
                value: (
                  <span className="ch-row ch-row-wrap" style={{ gap: 6 }}>
                    <IdChip value={delivery.merge_entry_id} onClick={() => { nav.openMergeQueue(delivery.merge_entry_id!, delivery.task_id ?? undefined); onCloseDrawer?.(); }} />
                    {delivery.merge_state && <StatusBadge value={delivery.merge_state} domain="review" />}
                  </span>
                ),
              }] : []),
              ...(delivery.source_push_operation_id ? [{
                label: "远端推送",
                value: <IdChip value={delivery.source_push_operation_id} onClick={() => nav.openOperation({ operationId: delivery.source_push_operation_id!, autoQuery: true })} />,
              }] : []),
              ...(releaseId ? [{
                label: "发布版本",
                value: (
                  <span className="ch-row ch-row-wrap" style={{ gap: 6 }}>
                    <IdChip value={releaseId} onClick={() => nav.openRelease(releaseId)} />
                    {delivery.release_valid === false && <StatusBadge value="invalid" label="已失效" />}
                    {delivery.release_valid === true && <StatusBadge value="valid" label="有效" />}
                  </span>
                ),
              }] : []),
            ]}
          />

          {hasStepsDetail && (
            <div className="ch-stack-sm">
              <StepRow title="镜像构建" step={delivery.build_step} operationId={delivery.build_operation_id} onInspectOperation={opId => nav.openOperation({ kind: "build", operationId: opId, autoQuery: true })} />
              <StepRow title="正式验收" step={delivery.final_check} onInspectOperation={opId => nav.openOperation({ operationId: opId, autoQuery: true })} />
              <StepRow title="发布验证" step={delivery.release_check} onInspectOperation={opId => nav.openOperation({ kind: "release_check", operationId: opId, autoQuery: true })} />
            </div>
          )}

          {config && config.inputs.length > 0 && (
            <div className="ch-table-wrap">
              <table className="ch-table" aria-label="运行配置清单">
                <caption>{config.compose_path} · {config.commit.slice(0, 12)}</caption>
                <thead><tr><th>服务</th><th>配置项</th><th>类型</th><th>读取位置</th><th>上线时</th></tr></thead>
                <tbody>
                  {config.inputs.map(input => (
                    <tr key={input.kind + ":" + input.name}>
                      <td>{input.services.join("、")}</td>
                      <td><code>{input.name}</code></td>
                      <td>{INPUT_NAMES[input.kind] ?? input.kind} {input.parameter_type ?? input.mode}</td>
                      <td><code>{input.target.replace(/^environment\./, "")}</code></td>
                      <td>{input.required ? "必填" : input.kind === "parameter" ? "有默认值" : "可选"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {mode === "drawer" && <JsonDrawer value={delivery} title="查看交付进度原始 JSON" />}
        </div>
      </details>

      <ConfirmDialog
        open={Boolean(confirmCancelTask)}
        title="确认停止开发任务？"
        confirmLabel="确认停止"
        danger
        busy={cancelingTask}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>将向任务提交取消申请，进行中的步骤会停止，已改动代码会保留。</p>
            <label className="ch-field">
              <span className="ch-field-label">停止原因（可选）</span>
              <input className="ch-input" maxLength={160} value={cancelTaskReason} disabled={cancelingTask} onChange={e => setCancelTaskReason(e.target.value)} placeholder="例如：改用新的实现方案" />
            </label>
          </div>
        }
        onCancel={() => { if (!cancelingTask) setConfirmCancelTask(null); }}
        onConfirm={() => { void runCancelTask(); }}
      />

      <ConfirmDialog
        open={Boolean(confirmCancelDeploy)}
        title="确认停止当前部署？"
        confirmLabel="提交停止申请"
        danger
        busy={cancelingDeploy}
        description={
          confirmCancelDeploy ? (
            <div className="ch-form-stack">
              <div>目标环境 <strong>{confirmCancelDeploy.envLabel}</strong> · 操作 <IdChip value={confirmCancelDeploy.operationId} /></div>
              <div>提交后不再执行后续部署步骤，已启动的步骤会安全结束并核对状态。</div>
            </div>
          ) : null
        }
        onCancel={() => { if (!cancelingDeploy) setConfirmCancelDeploy(null); }}
        onConfirm={() => { void runCancelDeployment(); }}
      />
    </section>
  );
}
