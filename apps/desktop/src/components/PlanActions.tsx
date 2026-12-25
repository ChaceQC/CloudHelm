import { useEffect, useState } from "react";
import { codeOf, objectPath } from "../api";
import type { AppNavigation } from "../lib/navigation";
import { useCommandAction } from "../lib/useCommandAction";
import type {
  BuildPlatform, ComposeNetworkSpec, Deployment, Json,
  RegistryCredentialListView, RegistryCredentialView,
} from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import {
  normalizeRegistrySources, RegistrySourcesEditor, ReleaseNetworksSummary,
  type ReleaseArtifactMeta, type RegistrySourceDraft,
} from "./CreatePlanModal";
import { ActionButton, Callout, ErrorNotice, IdChip } from "./Primitives";

interface PlanActionProps {
  hub: Hub;
  deployment: Deployment;
  nav: AppNavigation;
  refresh: () => void;
}

function RecoveryForm({ hub, deployment, nav }: Pick<PlanActionProps, "hub" | "deployment" | "nav">) {
  const { operation_id, observed_state_digest, recovery_release_ids: releases } = deployment;
  const plan = deployment.plan.value;
  const configId = plan.configuration.configuration.config_revision_id;
  const [releaseId, setReleaseId] = useState(releases[0]);
  const [hours, setHours] = useState(4);
  const [allowDatabaseRestart, setAllowDatabaseRestart] = useState(!!plan.allow_database_restart);
  const [registryRows, setRegistryRows] = useState<RegistrySourceDraft[]>(() =>
    (plan.registry_sources ?? []).map(src => ({
      role: src.role,
      registry_host: src.registry_host,
      repository: src.repository,
      manifest_digest: src.manifest_digest,
      config_digest: src.config_digest,
      platform: src.platform ?? plan.platform ?? "linux/amd64",
      credential_id: src.credential_id ?? "",
    })),
  );
  const [releaseDetail, setReleaseDetail] = useState<Json | null>(null);
  const [registryCredentials, setRegistryCredentials] = useState<RegistryCredentialView[]>([]);
  const [confirmed, setConfirmed] = useState(false);
  const [validationError, setValidationError] = useState("");
  const createAction = useCommandAction(hub);
  const route = objectPath(plan.project_id, "environments", plan.binding.binding_id) + "/deployment-plans";
  const recoveryLockKey = `plan:${deployment.plan.object_id}:recovery`;
  const submitting = createAction.isRunning(recoveryLockKey) || hub.isBusy(recoveryLockKey);
  const unavailable = hub.whyCannot("project.manage", recoveryLockKey)
    ?? (hub.pending.some(p => p.route === route) ? "请先核对上一次创建计划的结果" : undefined);
  const blocked = unavailable ?? (!confirmed ? "请确认恢复目标和影响" : undefined);

  useEffect(() => {
    let active = true;
    void hub.query<RegistryCredentialListView>(
      `/api/projects/${encodeURIComponent(plan.project_id)}/registry-credentials`,
      () => active,
    )
      .then(data => { if (active) setRegistryCredentials(data.items); })
      .catch(() => { if (active) setRegistryCredentials([]); });
    return () => { active = false; };
  }, [plan.project_id, hub.generation]);

  useEffect(() => {
    if (!releaseId) { setReleaseDetail(null); return; }
    let active = true;
    void hub.query<{ value: Json }>(objectPath(plan.project_id, "releases", releaseId), () => active)
      .then(data => { if (active) setReleaseDetail(data.value ?? (data as unknown as Json)); })
      .catch(() => { if (active) setReleaseDetail(null); });
    return () => { active = false; };
  }, [plan.project_id, releaseId, hub.generation]);

  const runtime = (releaseDetail?.runtime as Json | undefined) ?? {};
  const releaseNetworks = (runtime.networks as Record<string, ComposeNetworkSpec> | undefined) ?? {};
  const releaseServices = Object.keys((runtime.services as Record<string, Json> | undefined) ?? {});
  const releaseArtifacts = (releaseDetail?.artifacts as ReleaseArtifactMeta[] | undefined) ?? [];
  const releasePlatform = ((releaseDetail?.definition as Json | undefined)?.platform as BuildPlatform | undefined)
    ?? releaseArtifacts[0]?.platform
    ?? plan.platform
    ?? "linux/amd64";

  const create = async (event: React.FormEvent) => {
    event.preventDefault();
    if (blocked || submitting) return;
    setValidationError("");
    let registrySources;
    try {
      registrySources = normalizeRegistrySources(registryRows);
    } catch (reason) {
      setValidationError(codeOf(reason));
      return;
    }
    const body: Record<string, unknown> = {
      recovery_of: operation_id,
      release_id: releaseId,
      config_revision_id: configId,
      expected_environment_revision: deployment.environment_revision,
      expected_state_digest: observed_state_digest,
      start_before: new Date(hub.now() + hours * 3600_000).toISOString(),
    };
    if (registrySources.length > 0) {
      body.registry_sources = registrySources;
    }
    if (allowDatabaseRestart) {
      body.allow_database_restart = true;
    }
    const outcome = await createAction.run(route, body, "POST", {
      lockKey: recoveryLockKey,
      actionKey: recoveryLockKey,
    });
    const id = outcome.receipt?.result.object_id;
    if (outcome.ok && typeof id === "string") {
      setConfirmed(false);
      nav.openPlan(id);
    } else if (outcome.ok) {
      createAction.setError("请刷新计划列表，核对恢复计划是否已生成");
    }
  };

  const displayError = validationError || createAction.error;

  return (
    <form className="ch-card" onSubmit={create}>
      <h3 className="ch-section-title">根据停止时的环境状态生成恢复计划</h3>
      <label className="ch-field">
        <span className="ch-field-label">恢复目标</span>
        <select className="ch-select" value={releaseId} disabled={!!unavailable}
          onChange={event => { setReleaseId(event.target.value); setConfirmed(false); }}>
          {releases.map(id => <option key={id} value={id}>
            {id === plan.release_id ? "继续部署目标版本" : "切换到兼容的旧版本"} · {id}
          </option>)}
        </select>
      </label>
      <ReleaseNetworksSummary networks={releaseNetworks} />
      <label className="ch-field">
        <span className="ch-field-label">计划执行期限</span>
        <select className="ch-select" value={hours} disabled={!!unavailable}
          onChange={event => { setHours(Number(event.target.value)); setConfirmed(false); }}>
          {[1, 4, 12].map(value => <option key={value} value={value}>从提交起 {value} 小时内</option>)}
        </select>
      </label>
      <label className="ch-check">
        <input
          type="checkbox"
          checked={allowDatabaseRestart}
          disabled={!!unavailable}
          onChange={event => { setAllowDatabaseRestart(event.target.checked); setConfirmed(false); }}
        />
        <span>允许数据库凭据轮换与重启数据库服务</span>
      </label>
      <RegistrySourcesEditor
        services={releaseServices}
        artifacts={releaseArtifacts}
        defaultPlatform={releasePlatform}
        credentials={registryCredentials}
        rows={registryRows}
        setRows={next => { setRegistryRows(next); setConfirmed(false); }}
        disabled={!!unavailable}
      />
      <Callout tone="warn" title="生成计划后还需预检和批准">
        目标 <IdChip value={releaseId} />，沿用原计划配置 <IdChip value={configId} />，
        {deployment.observed_state?.database_revision && `保留数据库修订 ${deployment.observed_state.database_revision}，不执行迁移或降级。`}
        需要重建的应用服务会短暂中断，请在批准前核对新计划列出的服务。
      </Callout>
      <label className="ch-check">
        <input type="checkbox" checked={confirmed} disabled={!!unavailable} onChange={event => setConfirmed(event.target.checked)} />
        <span>我已核对目标版本、原配置和环境 r{deployment.environment_revision} 的服务{deployment.observed_state?.database_revision && "及数据库"}状态。</span>
      </label>
      <div className="ch-section-head">
        <span className="ch-muted">{unavailable}</span>
        <ActionButton type="submit" variant="primary" disabled={!!blocked || submitting} disabledReason={blocked}>
          {submitting ? "生成中…" : "生成恢复计划"}
        </ActionButton>
      </div>
      {displayError && <ErrorNotice code={displayError} prefix="生成恢复计划失败" />}
    </form>
  );
}

function ReworkPlanCard({ hub, deployment, nav }: Pick<PlanActionProps, "hub" | "deployment" | "nav">) {
  const { plan, status } = deployment;
  const [reason, setReason] = useState("");
  const reworkAction = useCommandAction(hub);
  const reworkLockKey = `plan:${plan.object_id}:rework`;
  const busy = reworkAction.isRunning(reworkLockKey) || hub.isBusy(reworkLockKey);
  const canShow = status !== "succeeded" && status !== "awaiting_remote_agent" && status !== "execution_registered";
  if (!canShow) return null;
  const disabledReason = hub.whyCannot("project.manage", reworkLockKey)
    ?? hub.whyCannot("task.command", reworkLockKey)
    ?? hub.whyCannot("workspace.write", reworkLockKey);

  const startRework = async () => {
    if (disabledReason || busy) return;
    const route = objectPath(plan.value.project_id, "deployment-plans", plan.object_id) + "/rework";
    const body: Record<string, unknown> = { collaboration_mode: "single" };
    if (reason.trim()) body.reason = reason.trim();
    const outcome = await reworkAction.run(route, body, "POST", {
      lockKey: reworkLockKey,
      actionKey: reworkLockKey,
    });
    const taskId = outcome.receipt?.result?.task_id;
    if (outcome.ok && typeof taskId === "string" && taskId) {
      void hub.refresh();
      nav.openTask(taskId, "overview");
    }
  };

  return (
    <section className="ch-card" style={{ marginBottom: 12 }}>
      <div className="ch-section-head">
        <h3 className="ch-section-title">部署问题返工修复</h3>
        <ActionButton
          type="button"
          variant="primary"
          size="sm"
          disabled={!!disabledReason || busy}
          disabledReason={disabledReason}
          onClick={() => { void startRework(); }}
        >
          <span>{busy ? "正在创建修复任务…" : "交由 Agent 返工修复"}</span>
        </ActionButton>
      </div>
      <span className="ch-muted">
        将自动带上本次部署的预检/执行失败详情与目标机占用端口信息，在最新主线提交上创建并启动修复任务，修复合并后自动重新打包发布。
      </span>
      <label className="ch-field">
        <span className="ch-field-label">补充说明（可选）</span>
        <input
          className="ch-input"
          placeholder="例如：把宿主机端口改为 18080，或补充其他需要修改的问题"
          value={reason}
          maxLength={2000}
          disabled={!!disabledReason || busy}
          onChange={e => setReason(e.target.value)}
        />
      </label>
      {reworkAction.error && <ErrorNotice code={reworkAction.error} prefix="发起返工修复失败" />}
    </section>
  );
}

export function PlanActions({ hub, deployment, nav, refresh }: PlanActionProps) {
  const [confirming, setConfirming] = useState(false);
  const [submitted, setSubmitted] = useState(false);
  const cancelAction = useCommandAction(hub);
  const { plan, status, operation_id: operationId, control_revision, cancellation_status: cancellation } = deployment;
  const reworkCard = <ReworkPlanCard hub={hub} deployment={deployment} nav={nav} />;
  if (!operationId || control_revision == null || status === "succeeded" || status === "closeout_pending"
      || status === "closed_retained" || cancellation === "cancel_requested") return reworkCard;
  if (cancellation === "stopped") {
    if (deployment.execution_revision !== deployment.environment_revision) return reworkCard;
    if (plan.value.step_inputs.artifact_prepare && deployment.step_progress.every(step =>
      ["artifact_prepare", "runtime_input_check"].includes(step.step_id)
      || step.status === "not_started" || step.status === "permit_issued")) return reworkCard;
    if (!deployment.recovery_release_ids.length || !deployment.observed_state_digest) {
      return <>
        {reworkCard}
        <Callout tone="info" title="当前没有可用的恢复版本">
          {plan.value.step_inputs.health_verify?.database_revision === null
            ? "请核对服务版本和原操作的停止记录，等待节点上报最新状态后刷新。"
            : "请核对原操作的迁移结果，等待节点上报最新状态后刷新。只有数据库修订、应用版本和停止记录相符时才能恢复服务。"}
        </Callout>
      </>;
    }
    return <>
      {reworkCard}
      <RecoveryForm key={deployment.observed_state_digest} hub={hub} deployment={deployment} nav={nav} />
    </>;
  }
  if (submitted) return <>{reworkCard}<Callout>取消申请已受理，正在查询原操作的停止进度。</Callout></>;

  const route = objectPath(plan.value.project_id, "deployment-operations", operationId) + "/cancel";
  const cancelLockKey = `plan:${plan.object_id}:cancel`;
  const cancelling = cancelAction.isRunning(cancelLockKey) || hub.isBusy(cancelLockKey);
  const permissionOrPendingBlocked = hub.whyCannot("deployment.approve")
    ?? (hub.pending.some(p => p.route === route) ? "请先核对上次取消申请的结果" : undefined);
  const blocked = hub.whyCannot("deployment.approve", cancelLockKey)
    ?? (hub.pending.some(p => p.route === route) ? "请先核对上次取消申请的结果" : undefined);

  const cancel = async () => {
    if (cancelling || permissionOrPendingBlocked) return;
    const outcome = await cancelAction.run(
      route,
      { plan_digest: plan.digest, expected_control_revision: control_revision },
      "POST",
      { lockKey: cancelLockKey, actionKey: cancelLockKey },
    );
    if (outcome.ok) {
      setConfirming(false);
      setSubmitted(true);
      refresh();
    }
  };
  return (
    <>
      {reworkCard}
      <section className="ch-section">
        <div className="ch-section-head">
          <span className="ch-muted">{blocked ?? "要恢复未完成的部署，请先申请停止，待节点确认后再选择恢复版本。"}</span>
          <ActionButton
            type="button"
            variant="danger"
            disabled={!!blocked || cancelling}
            disabledReason={blocked}
            onClick={() => {
              cancelAction.clearError();
              setConfirming(true);
            }}
          >
            {cancelling ? "提交中…" : "申请取消部署"}
          </ActionButton>
        </div>
        <ConfirmDialog
          open={confirming}
          title="确认申请停止部署？"
          confirmLabel="提交取消申请"
          busy={cancelling}
          confirmDisabled={!cancelling && Boolean(permissionOrPendingBlocked)}
          confirmDisabledReason={permissionOrPendingBlocked}
          onCancel={() => {
            if (!cancelling) {
              setConfirming(false);
              cancelAction.clearError();
            }
          }}
          onConfirm={() => { void cancel(); }}
          description={
            <div className="ch-form-stack">
              <div>目标环境 <IdChip value={plan.value.binding.environment_id} /> · 操作 <IdChip value={operationId} /></div>
              <div>提交后不再执行后续步骤，已部署的改动会保留。</div>
              {cancelAction.error && <ErrorNotice code={cancelAction.error} prefix="提交取消申请失败" />}
            </div>
          }
        />
        {!confirming && cancelAction.error && <ErrorNotice code={cancelAction.error} prefix="提交取消申请失败" />}
      </section>
    </>
  );
}
