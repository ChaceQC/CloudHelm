import { useState } from "react";
import { codeOf, objectPath, taskPath } from "../api";
import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { explainCode, INCIDENT_REMEDIATION_STATUS_LABELS } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import type {
  DeliveryActionHint,
  DeliveryDeployment,
  DeliveryProgress as DeliveryProgressData,
  DeliveryStep,
  Deployment,
  Task,
} from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconArrowUpRight, IconPlay, IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid, StatusBadge } from "./Primitives";

export type DeliveryProgressView = DeliveryProgressData;

const ORIGIN_LABELS: Record<DeliveryProgressData["origin"], string> = {
  requirement: "需求开发",
  adoption: "部署方案采纳",
  deployment_rework: "部署失败返工",
  incident_repair: "线上故障修复",
  source_revision: "已有源码提交",
  release: "已有版本重部署",
};

const STEP_NAMES: Record<DeliveryStep["kind"], string> = {
  task: "开发",
  agent_run: "Agent 执行",
  autopilot: "自动流程",
  merge: "合入",
  git_push: "推送合入提交",
  build: "镜像构建",
  final_check: "正式验收",
  release_check: "发布验证",
  release: "发布版本",
  deployment_plan: "部署计划",
  deployment: "部署",
  monitoring: "上线观察",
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
  approval_pending: "待审批",
  config_needed: "待补配置",
  rejected: "计划未通过",
  waiting_external: "等待结果",
  waiting_user: "等待处理",
  pending_first_sample: "等待首轮样本",
  passed: "观察通过",
  failed: "观察未通过",
  gap: "监测缺口",
};

const MONITORING_LABELS: Record<NonNullable<DeliveryDeployment["monitoring_status"]>, string> = {
  disabled: "未启用监测",
  pending_first_sample: "上线观察 · 等待首轮样本",
  passed: "上线观察通过",
  failed: "上线观察失败",
  gap: "上线观察 · 监测缺口",
};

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
  title,
  step,
  operationId,
  onInspectOperation,
}: {
  title: string;
  step?: DeliveryStep | null;
  operationId?: string | null;
  onInspectOperation?: (opId: string) => void;
}) {
  if (!step && !operationId) return null;
  const opId = operationId || step?.object_id || null;
  return (
    <div className="ch-card-subtle" style={{ gap: 6 }}>
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <strong style={{ fontSize: 13 }}>{title}</strong>
          {step && <StatusBadge value={step.state} label={STATE_LABELS[step.state]} />}
        </div>
        {opId && onInspectOperation && (
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            onClick={() => onInspectOperation(opId)}
          >
            查看原操作
          </button>
        )}
      </div>
      {step && (step.reason_code || step.resume_by) && (
        <div className="ch-muted" style={{ fontSize: 12, display: "flex", gap: 8, flexWrap: "wrap" }}>
          <StepDetails reason_code={step.reason_code} resume_by={step.resume_by} />
        </div>
      )}
    </div>
  );
}

export function DeliveryProgress({
  hub,
  delivery,
  nav,
  mode = "inline",
  onRefresh,
  onCloseDrawer,
}: {
  hub: Hub;
  delivery: DeliveryProgressData;
  nav: AppNavigation;
  mode?: "inline" | "drawer";
  onRefresh?: () => void;
  onCloseDrawer?: () => void;
}) {
  const controlAction = useCommandAction(hub);
  const [confirmCancelTask, setConfirmCancelTask] = useState<string | null>(null);
  const [cancelTaskReason, setCancelTaskReason] = useState("");
  const [confirmCancelDeploy, setConfirmCancelDeploy] = useState<{ operationId: string; planId: string; envLabel: string } | null>(null);
  const [localError, setLocalError] = useState("");

  const { last_completed: last, current, final_result: result, release_id: releaseId } = delivery;
  const step = current ?? result;
  const config = delivery.configuration;
  const envNameMap = new Map(hub.environments.map(env => [env.binding_id, env.environment_id]));
  const targets = new Map(delivery.deployments.map(target => [target.binding_id, target]));
  const actionHints = delivery.actions ?? [];
  const relatedItems = delivery.related ?? [];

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
      const outcome = await controlAction.run(
        `${taskPath(taskId)}/${verb}`,
        {
          expected_version: latest.version,
          expected_control_revision: latest.control_revision,
          expected_input_validity_revision: latest.input_validity_revision,
        },
        "POST",
        { lockKey, actionKey: lockKey },
      );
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
      const outcome = await controlAction.run(
        `${taskPath(confirmCancelTask)}/cancel`,
        {
          expected_version: latest.version,
          expected_control_revision: latest.control_revision,
          cancel_reason: cancelTaskReason.trim() || "用户在交付进度中停止任务",
        },
        "POST",
        { lockKey, actionKey: lockKey },
      );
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
      const detail = await hub.query<Deployment>(
        objectPath(delivery.project_id, "deployment-plans", planId),
      );
      if (detail.control_revision == null) {
        setLocalError("当前部署还没有可取消的控制版本，请刷新后重试");
        return;
      }
      const route = `${objectPath(delivery.project_id, "deployment-operations", operationId)}/cancel`;
      const outcome = await controlAction.run(
        route,
        {
          plan_digest: detail.plan.digest,
          expected_control_revision: detail.control_revision,
        },
        "POST",
        { lockKey, actionKey: lockKey },
      );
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
      case "pause_task":
        void runTaskToggle(hint.target_id, "pause");
        return;
      case "resume_task":
        void runTaskToggle(hint.target_id, "resume");
        return;
      case "cancel_task":
        setCancelTaskReason("");
        setConfirmCancelTask(hint.target_id);
        return;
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
      case "approve_plan":
        nav.openPlan(hint.target_id);
        return;
      case "fill_config": {
        const bid = hint.binding_id ?? delivery.binding_ids[0];
        if (!bid) return;
        const relId = hint.release_id ?? delivery.release_id ?? undefined;
        if (nav.openConfigureEnvironment) {
          nav.openConfigureEnvironment(bid, relId, delivery.delivery_id);
        } else {
          nav.openDeploy(bid, "environments");
        }
        onCloseDrawer?.();
        return;
      }
      case "submit_human_test": {
        const tid = delivery.task_id ?? hint.target_id;
        if (tid) {
          nav.openTask(tid, "human_test");
          onCloseDrawer?.();
        }
        return;
      }
      case "open_handoff": {
        if (delivery.task_id) {
          nav.openTask(delivery.task_id, "agent");
          onCloseDrawer?.();
        }
        return;
      }
      case "inspect_operation":
        nav.openOperation({ operationId: hint.target_id, autoQuery: true });
        return;
      case "open_incident":
        nav.openIncident(hint.target_id);
        onCloseDrawer?.();
        return;
    }
  };

  const openConfigForEnv = (bindingId: string) => {
    if (nav.openConfigureEnvironment) {
      nav.openConfigureEnvironment(bindingId, releaseId ?? undefined, delivery.delivery_id);
    } else {
      nav.openDeploy(bindingId, "environments");
    }
    onCloseDrawer?.();
  };

  const actionError = localError || controlAction.error;
  const cancelingTask = controlAction.isRunning(`delivery:${delivery.delivery_id}:task:cancel`);
  const cancelingDeploy = confirmCancelDeploy
    ? controlAction.isRunning(`delivery:${delivery.delivery_id}:deploy:cancel:${confirmCancelDeploy.operationId}`)
    : false;

  return (
    <section className={mode === "drawer" ? "ch-form-stack" : "ch-card"} aria-label="交付进度">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div className="ch-btn-group" style={{ flexWrap: "wrap" }}>
          <h3 className="ch-section-title">交付进度</h3>
          <span className="ch-code-tag">{ORIGIN_LABELS[delivery.origin] ?? delivery.origin}</span>
          <IdChip
            value={delivery.delivery_id}
            onClick={mode === "inline" ? () => nav.openDelivery(delivery.delivery_id) : undefined}
          />
        </div>
        <div className="ch-btn-group">
          {last && last.kind !== result?.kind && (
            <span className="ch-muted" style={{ fontSize: 12 }}>最近完成 · {STEP_NAMES[last.kind] ?? last.kind}</span>
          )}
          {mode === "inline" && (
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              onClick={() => nav.openDelivery(delivery.delivery_id)}
            >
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

      {step && (
        <div className="ch-card-subtle" style={{ gap: 6 }}>
          <div className="ch-btn-group" style={{ flexWrap: "wrap" }}>
            <strong>{current ? "当前阶段" : "最终结果"} · {STEP_NAMES[step.kind] ?? step.kind}</strong>
            <StatusBadge value={step.state} label={STATE_LABELS[step.state]} />
            <StepDetails reason_code={step.reason_code} resume_by={step.resume_by} />
            {result?.kind === "task" && result.state === "completed" && <span>如需发布，请手动发起。</span>}
            {result?.kind === "release" && <span>本次未选择部署环境。</span>}
          </div>
        </div>
      )}

      {delivery.release_valid === false && (
        <Callout tone="danger" title="该交付关联的 Release 已失效或撤销">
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
            const isWriteAction = hint.action === "pause_task"
              || hint.action === "resume_task"
              || hint.action === "cancel_task"
              || hint.action === "cancel_deployment";
            const disabled = hint.allowed === false
              || (isWriteAction && !hub.writable)
              || controlAction.running;
            const disabledReason = hint.allowed === false
              ? (hint.reason_code ? explainCode(hint.reason_code).title : "当前账号无权执行此操作")
              : isWriteAction
                ? hub.whyCannot()
                : undefined;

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

      {/* 来源与全链路引用 */}
      {mode === "drawer" && (
        <div className="ch-card">
          <h4 className="ch-section-title" style={{ fontSize: 13 }}>交付链与关联对象</h4>
          <KeyValueGrid
            items={[
              { label: "来源方式", value: ORIGIN_LABELS[delivery.origin] ?? delivery.origin },
              { label: "目标分支", value: <span className="ch-code-inline">{delivery.target_branch.replace(/^refs\/heads\//, "")}</span> },
              { label: "起始提交", value: <IdChip value={delivery.source_commit} /> },
              ...(delivery.source_revision_id ? [{ label: "源码版本", value: <IdChip value={delivery.source_revision_id} /> }] : []),
              ...(delivery.parent_delivery_id ? [{
                label: "上级交付",
                value: <IdChip value={delivery.parent_delivery_id} onClick={() => nav.openDelivery(delivery.parent_delivery_id!)} />,
              }] : []),
              ...(delivery.incident_id ? [{
                label: "触发故障",
                value: <IdChip value={delivery.incident_id} onClick={() => { nav.openIncident(delivery.incident_id!); onCloseDrawer?.(); }} />,
              }] : []),
              ...(delivery.source_deployment_id ? [{
                label: "源部署操作",
                value: <IdChip value={delivery.source_deployment_id} onClick={() => nav.openOperation({ kind: "deployment", operationId: delivery.source_deployment_id!, autoQuery: true })} />,
              }] : []),
              ...(delivery.task_id ? [{
                label: "开发任务",
                value: (
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <IdChip value={delivery.task_id} onClick={() => { nav.openTask(delivery.task_id!); onCloseDrawer?.(); }} />
                    {delivery.task_state && <StatusBadge value={delivery.task_state} domain="task" />}
                  </span>
                ),
              }] : []),
              ...(delivery.merge_entry_id ? [{
                label: "合并队列",
                value: (
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <IdChip
                      value={delivery.merge_entry_id}
                      onClick={() => { nav.openMergeQueue(delivery.merge_entry_id!, delivery.task_id ?? undefined); onCloseDrawer?.(); }}
                    />
                    {delivery.merge_state && <StatusBadge value={delivery.merge_state} domain="review" />}
                  </span>
                ),
              }] : []),
              ...(delivery.source_push_operation_id ? [{
                label: "远端推送",
                value: <IdChip value={delivery.source_push_operation_id} onClick={() => nav.openOperation({ operationId: delivery.source_push_operation_id!, autoQuery: true })} />,
              }] : []),
              ...(releaseId ? [{
                label: "生成版本 (Release)",
                value: (
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                    <IdChip value={releaseId} onClick={() => nav.openRelease(releaseId)} />
                    {delivery.release_valid === false && <StatusBadge value="invalid" label="已失效" />}
                    {delivery.release_valid === true && <StatusBadge value="valid" label="有效" />}
                  </span>
                ),
              }] : []),
            ]}
          />
        </div>
      )}

      {/* 构建、正式验收与发布验证步骤 */}
      {(delivery.build_operation_id || delivery.build_step || delivery.final_check || delivery.release_check) && (
        <div className="ch-form-stack" style={{ gap: 6 }}>
          <StepRow
            title="镜像构建"
            step={delivery.build_step}
            operationId={delivery.build_operation_id}
            onInspectOperation={opId => nav.openOperation({ kind: "build", operationId: opId, autoQuery: true })}
          />
          <StepRow
            title="正式验收"
            step={delivery.final_check}
            onInspectOperation={opId => nav.openOperation({ operationId: opId, autoQuery: true })}
          />
          <StepRow
            title="发布验证"
            step={delivery.release_check}
            onInspectOperation={opId => nav.openOperation({ kind: "release_check", operationId: opId, autoQuery: true })}
          />
        </div>
      )}

      {/* 运行配置输入清单 */}
      {config && config.inputs.length > 0 && (
        <details className="ch-disclosure">
          <summary>
            <span>
              {delivery.merge_state === "merged" ? "合入版本" : "集成候选"} · 运行配置 {config.inputs.length} 项
              {" · "}<code title={config.commit}>{config.commit.slice(0, 12)}</code>
            </span>
          </summary>
          <div className="ch-disclosure-body ch-table-wrap">
            <table className="ch-table" aria-label="运行配置清单">
              <caption>{config.compose_path}</caption>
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
        </details>
      )}

      {/* 目标环境部署列表 */}
      {delivery.binding_ids.length > 0 && (
        <div className="ch-form-stack" style={{ gap: 8 }}>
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
                <div className="ch-btn-group" style={{ flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm"
                    onClick={() => { nav.openDeploy(id, "environments"); onCloseDrawer?.(); }}
                  >
                    {index + 1}. {envLabel}
                  </button>
                  {state
                    ? <StatusBadge value={state} domain="deployment" label={STATE_LABELS[state]} />
                    : <span className="ch-muted">{releaseId ? "尚未生成计划" : "尚未发布"}</span>}
                  {monStatus && monStatus !== "disabled" && (
                    <StatusBadge
                      value={monStatus}
                      label={
                        requiredProbes > 0
                          ? `${MONITORING_LABELS[monStatus]}（${passedProbes}/${requiredProbes} 探针）`
                          : MONITORING_LABELS[monStatus]
                      }
                    />
                  )}
                  {target && <StepDetails reason_code={target.reason_code} resume_by={target.resume_by} />}
                  {state === "config_needed" && (
                    <button
                      type="button"
                      className="ch-btn ch-btn-sm ch-btn-primary"
                      onClick={() => openConfigForEnv(id)}
                    >
                      去补充配置
                    </button>
                  )}
                  {planId && (
                    <button type="button" className="ch-btn ch-btn-sm" onClick={() => nav.openPlan(planId)}>
                      查看计划
                    </button>
                  )}
                  {opId && (
                    <button
                      type="button"
                      className="ch-btn ch-btn-sm"
                      onClick={() => nav.openOperation({ kind: "deployment", operationId: opId, autoQuery: true })}
                    >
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
        <div className="ch-form-stack" style={{ gap: 8 }}>
          <h4 className="ch-section-title" style={{ fontSize: 13 }}>关联故障与后续处置 ({relatedItems.length})</h4>
          {relatedItems.map((rel, idx) => (
            <div key={`${rel.binding_id}:${rel.incident_id ?? idx}:${rel.repair_delivery_id ?? ""}`} className="ch-card-subtle" style={{ gap: 6 }}>
              <div className="ch-btn-group" style={{ flexWrap: "wrap" }}>
                <span className="ch-mono" style={{ fontSize: 12, fontWeight: 600 }}>
                  {envNameMap.get(rel.binding_id) || shortenId(rel.binding_id, 12, 4)}
                </span>
                {rel.incident_id && (
                  <IdChip
                    value={rel.incident_id}
                    label="故障"
                    onClick={() => { nav.openIncident(rel.incident_id!); onCloseDrawer?.(); }}
                  />
                )}
                {rel.incident_state && <StatusBadge value={rel.incident_state} domain="incident" />}
                {rel.remediation_status && (
                  <span className="ch-code-tag">
                    {INCIDENT_REMEDIATION_STATUS_LABELS[rel.remediation_status] ?? rel.remediation_status}
                  </span>
                )}
              </div>
              <div className="ch-btn-group" style={{ flexWrap: "wrap" }}>
                {rel.restart_operation_id && (
                  <IdChip
                    value={rel.restart_operation_id}
                    label="重启操作"
                    onClick={() => nav.openOperation({ operationId: rel.restart_operation_id!, autoQuery: true })}
                  />
                )}
                {rel.rollback_plan_id && (
                  <IdChip
                    value={rel.rollback_plan_id}
                    label="回滚计划"
                    onClick={() => nav.openPlan(rel.rollback_plan_id!)}
                  />
                )}
                {rel.repair_task_id && (
                  <IdChip
                    value={rel.repair_task_id}
                    label="修复任务"
                    onClick={() => { nav.openTask(rel.repair_task_id!); onCloseDrawer?.(); }}
                  />
                )}
                {rel.repair_delivery_id && (
                  <IdChip
                    value={rel.repair_delivery_id}
                    label="修复交付"
                    onClick={() => nav.openDelivery(rel.repair_delivery_id!)}
                  />
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {mode === "drawer" && <JsonDrawer value={delivery} title="查看交付进度原始 JSON" />}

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
              <input
                className="ch-input"
                maxLength={160}
                value={cancelTaskReason}
                disabled={cancelingTask}
                onChange={e => setCancelTaskReason(e.target.value)}
                placeholder="例如：改用新的实现方案"
              />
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
              <div>
                目标环境 <strong>{confirmCancelDeploy.envLabel}</strong> · 操作 <IdChip value={confirmCancelDeploy.operationId} />
              </div>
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
