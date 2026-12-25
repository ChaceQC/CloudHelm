import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { ArtifactReviewCard } from "./components/ArtifactReviewCard";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { HumanTestConclusionForm } from "./components/HumanTestConclusionForm";
import { IconChevronDown, IconClose, IconEye, IconRefresh } from "./components/Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { PreviewEntriesSection } from "./components/StandalonePreviewCard";
import type { AppNavigation } from "./lib/navigation";
import {
  PREVIEW_ACCESS_HINTS, PREVIEW_MODE_LABELS, PREVIEW_REVOCATION_STATES,
  previewOpenLabel,
} from "./lib/preview";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import type { HumanTestEnvironment, HumanTestSession, PendingCommand, PreviewAccessParameters, Task } from "./types";
import type { Hub } from "./useHub";

const stateDescriptions: Record<HumanTestSession["state"], string> = {
  preparing: "正在准备隔离预览环境，完成后可直接打开体验。",
  awaiting_human: "预览已就绪，请打开预览窗口并体验应用。",
  testing: "人工测试进行中，体验完成后请在下方提交结论。",
  completed: "本轮人工测试已记录最终结论。",
  expired: "本轮人工测试已到期结束。",
  cancelled: "本轮人工测试已取消。",
};

const artifactReviewDescriptions: Record<HumanTestSession["state"], string> = {
  preparing: "正在准备产物与验收报告核验。",
  awaiting_human: "产物与验收报告已就绪，请核验后提交结论。",
  testing: "产物核验进行中，核对完成后请在下方提交结论。",
  completed: "本轮核验已记录最终结论。",
  expired: "本轮核验已到期结束。",
  cancelled: "本轮核验已取消。",
};

const conclusionLabels = {
  passed: "通过",
  changes_requested: "需要修改",
  skipped: "跳过 · 未执行人工验证",
};

const sessionPath = (id: string) => `/api/human-tests/${encodeURIComponent(id)}`;
const taskGuard = (task: Task) => ({
  expected_version: task.version,
  expected_control_revision: task.control_revision,
  expected_input_validity_revision: task.input_validity_revision,
});
const deadlineAfter = (ready: string | null, hours: number) =>
  ready ? new Date(Date.parse(ready) + hours * 3600000).toISOString() : null;

const AUTO_POLL_INTERVAL_MS = 3500;
const FOCUS_REFRESH_THROTTLE_MS = 400;

export function HumanTestRound({
  hub,
  task,
  nav,
  session,
  latest,
  fresh = true,
  onRefresh,
}: {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  session: HumanTestSession;
  latest: boolean;
  fresh?: boolean;
  onRefresh?: () => void;
}) {
  const isArtifactReview = session.verification_mode === "artifact_review";
  const environmentId = session.environment_id;
  const canReadEnv = Boolean(hub.snapshot?.available_actions.includes("resource.read"));

  const [confirmCancel, setConfirmCancel] = useState(false);
  const [confirmStopEnv, setConfirmStopEnv] = useState(false);
  const [confirmResetAccess, setConfirmResetAccess] = useState(false);
  const [preparingStop, setPreparingStop] = useState(false);
  const [manualEnvRefreshing, setManualEnvRefreshing] = useState(false);

  const roundAction = useCommandAction(hub);
  const envAction = useCommandAction(hub);

  const envResetKey = JSON.stringify([
    hub.generation ?? "",
    hub.identity?.session_id ?? "",
    session.session_id,
    environmentId ?? "",
  ]);

  const envQuery = useScopedQuery<HumanTestEnvironment>({
    hub,
    route: environmentId && !isArtifactReview
      ? `/api/preview-environments/${encodeURIComponent(environmentId)}`
      : undefined,
    enabled: Boolean(environmentId && !isArtifactReview && hub.connection === "live" && canReadEnv),
    resetKey: envResetKey,
    deps: [hub.previewRevision, session.revision, hub.domainRevs.tasks],
  });

  const environment = envQuery.data ?? null;

  useEffect(() => {
    if (!envQuery.loading && !envQuery.refreshing) {
      setManualEnvRefreshing(false);
    }
  }, [envQuery.loading, envQuery.refreshing]);

  useEffect(() => {
    setConfirmCancel(false);
    setConfirmStopEnv(false);
    setConfirmResetAccess(false);
    setPreparingStop(false);
    roundAction.clearError();
    envAction.clearError();
  }, [session.session_id, environmentId]);

  const assigned = hub.identity?.user_id === session.tester.subject_id;
  const current = latest && fresh && hub.writable && task.version >= session.task_version;
  const active = session.state === "awaiting_human" || session.state === "testing";
  const controllable = session.state === "preparing" || active;
  const previewRound = !isArtifactReview && latest && controllable;

  // 安全约束：离开或切换活跃预览轮次时立即关闭已打开的隔离预览窗口。
  useLayoutEffect(() => {
    if (previewRound) return () => hub.closePreviews();
  }, [session.session_id, environmentId, previewRound]);

  const revocations = environment?.revocation_status ? environment.revocation_status.split(",").filter(Boolean) : [];
  const proxiesClosed = revocations.length > 0 && revocations.every(v => v === "effective" || v === "effective_late");

  const isTerminalSession = Boolean(session.conclusion)
    || session.state === "completed"
    || session.state === "expired"
    || session.state === "cancelled";
  const hasPendingRevocation = Boolean(
    environment && (
      environment.my_access === "revoking"
      || (revocations.length > 0 && !proxiesClosed)
    ),
  );
  const hasPendingEnvTransition = Boolean(
    environment && (
      environment.state === "preparing"
      || environment.state === "starting"
      || environment.state === "stopping"
    ),
  );
  const shouldAutoPoll = latest
    && hub.connection === "live"
    && !isTerminalSession
    && (controllable || hasPendingRevocation || hasPendingEnvTransition);

  const envBusyRef = useRef(false);
  envBusyRef.current = envQuery.loading || envQuery.refreshing;
  const lastFocusRefreshRef = useRef(0);
  const silentRefreshRef = useRef<() => void>(() => {});
  silentRefreshRef.current = () => {
    if (environmentId && !isArtifactReview && canReadEnv) {
      envQuery.reload();
    }
    onRefresh?.();
  };

  // Phase 2 保留：活跃态每 3.5 秒静默自动轮询，切回桌面端窗口时立即静默刷新解锁；到达终态自动停止。
  useEffect(() => {
    if (!shouldAutoPoll) return;
    const intervalId = window.setInterval(() => {
      if (document.visibilityState === "hidden") return;
      if (envBusyRef.current) return;
      silentRefreshRef.current();
    }, AUTO_POLL_INTERVAL_MS);

    const triggerFocusRefresh = () => {
      const now = Date.now();
      if (now - lastFocusRefreshRef.current < FOCUS_REFRESH_THROTTLE_MS) return;
      lastFocusRefreshRef.current = now;
      silentRefreshRef.current();
    };
    const handleVisibility = () => {
      if (document.visibilityState === "visible") triggerFocusRefresh();
    };

    window.addEventListener("focus", triggerFocusRefresh);
    document.addEventListener("visibilitychange", handleVisibility);
    return () => {
      window.clearInterval(intervalId);
      window.removeEventListener("focus", triggerFocusRefresh);
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, [shouldAutoPoll]);

  const guard = { ...taskGuard(task), expected_session_revision: session.revision };
  const route = sessionPath(session.session_id);

  const activityLockKey = `human-test:${session.session_id}:activity`;
  const renewLockKey = `human-test:${session.session_id}:renew`;
  const cancelLockKey = `human-test:${session.session_id}:cancel`;
  const readyLockKey = `human-test:${session.session_id}:ready`;
  const revokeLockKey = `human-test:${session.session_id}:revoke`;
  const stopLockKey = environmentId ? `preview-env:${environmentId}:stop` : `human-test:${session.session_id}:stop`;

  const markingActivity = roundAction.isRunning("activity");
  const renewing = roundAction.isRunning("renew");
  const cancelling = roundAction.isRunning("cancel");
  const opening = envAction.isRunning("open");
  const readying = envAction.isRunning("ready");
  const revoking = envAction.isRunning("revoke");
  const stoppingEnv = preparingStop || envAction.isRunning("stop");

  const canEnter = current && assigned && hub.can("human_test.enter");
  const enterReason = !latest ? "历史轮次仅支持只读查阅"
    : !fresh ? "人测列表尚未刷新到当前版本"
      : !assigned ? "仅本轮指定测试人可执行此操作"
        : hub.whyCannot("human_test.enter");
  const isLocalDev = environment?.client_route === "local_dev_browser";
  const authorized = isArtifactReview
    ? active
    : environment?.state === "ready" && !environment.reason && !envQuery.error
      && (environment.my_access === "redeemed"
        || (isLocalDev && (!environment.my_access || environment.my_access === "pending_redemption")));
  const openLabel = environment ? previewOpenLabel(environment.preview_mode) : "";
  const authorizationId = environment?.my_authorization_id;
  const canOpen = environment?.state === "ready" && !environment.reason && !authorizationId
    && environment.client_route === "tauri_windows_webview2";

  const canStopEnv = !!environmentId
    && hub.writable
    && hub.can("operation.stop", stopLockKey)
    && hub.can("resource.read");
  const stopEnvDisabledReason = hub.whyCannot("operation.stop", stopLockKey) ?? hub.whyCannot("resource.read");
  const showStopPreviewBtn = !isArtifactReview
    && Boolean(environmentId)
    && environment?.state !== "stopped"
    && environment?.state !== "stopping";
  const canCancelRound = current && controllable && (canEnter || hub.can("task.command", cancelLockKey));
  const cancelDisabledReason = !controllable
    ? "当前轮次已结束"
    : !current ? "请等待当前状态同步完成"
      : !(canEnter || hub.can("task.command", cancelLockKey))
        ? (enterReason ?? hub.whyCannot("task.command", cancelLockKey))
        : undefined;

  const testerDisplay = session.tester_display_name?.trim();
  const concludedByDisplay = session.concluded_by_display_name?.trim();

  const activePendingOf = (candidate: PendingCommand | null) =>
    candidate && hub.pending.some(p => p.idempotency_key === candidate.idempotency_key) ? candidate : null;

  const roundPending = activePendingOf(roundAction.pendingConflict);
  const envPending = activePendingOf(envAction.pendingConflict);

  const renderRetryButton = (
    pendingCmd: PendingCommand | null,
    onClear: () => void,
    onError: (msg: string) => void,
    onSuccess?: () => void,
  ) => {
    if (!pendingCmd) return undefined;
    const retryLock = `retry:${pendingCmd.idempotency_key}`;
    const retrying = hub.isBusy(retryLock);
    return (
      <ActionButton
        size="sm"
        disabled={!hub.connectedLive || retrying}
        disabledReason={hub.whyCannot(undefined, retryLock)}
        onClick={() => {
          void hub.retry(pendingCmd).then(res => {
            if (res.ok) {
              onClear();
              onSuccess?.();
            } else if (res.error) {
              onError(res.error);
            }
          });
        }}
      >
        {retrying ? "正在核对…" : "核对结果"}
      </ActionButton>
    );
  };

  const handleManualEnvRefresh = () => {
    setManualEnvRefreshing(true);
    envQuery.reload();
  };

  const triggerOpen = () => {
    if (!environmentId || !hub.generation || !canEnter || opening) return;
    void envAction.runCustom("open", async () => {
      try {
        await hub.openPreview(environmentId, hub.previewRevision);
        return { ok: true };
      } catch (reason) {
        if (sessionChanged(reason)) return { ok: false };
        return { ok: false, error: codeOf(reason) };
      }
    });
  };

  const handleMarkActivity = async () => {
    const outcome = await roundAction.run(`${route}/activity`, guard, "POST", {
      actionKey: "activity",
      lockKey: activityLockKey,
    });
    if (outcome.ok) onRefresh?.();
  };

  const handleRenew = async () => {
    const outcome = await roundAction.run(`${route}/renew`, guard, "POST", {
      actionKey: "renew",
      lockKey: renewLockKey,
    });
    if (outcome.ok) onRefresh?.();
  };

  const handleConfirmReady = async () => {
    const outcome = await envAction.run(`${route}/ready`, guard, "POST", {
      actionKey: "ready",
      lockKey: readyLockKey,
    });
    if (outcome.ok) {
      envQuery.reload();
      onRefresh?.();
    }
  };

  const handleRevokeAccess = async () => {
    if (!authorizationId || revoking) return;
    const outcome = await envAction.run(
      `/api/preview-authorizations/${encodeURIComponent(authorizationId)}/revoke`,
      {},
      "POST",
      { actionKey: "revoke", lockKey: revokeLockKey },
    );
    if (outcome.ok) {
      hub.closePreviews();
      setConfirmResetAccess(false);
      envQuery.reload();
      onRefresh?.();
    }
  };

  const handleCancelRound = async () => {
    if (cancelling) return;
    const outcome = await roundAction.run(`${route}/cancel`, guard, "POST", {
      actionKey: "cancel",
      lockKey: cancelLockKey,
    });
    if (outcome.ok) {
      hub.closePreviews();
      setConfirmCancel(false);
      onRefresh?.();
    }
  };

  const handleStopEnvironment = async () => {
    if (!environmentId || stoppingEnv) return;
    envAction.clearError();
    const encoded = encodeURIComponent(environmentId);
    setPreparingStop(true);
    let params: PreviewAccessParameters;
    try {
      params = await hub.query<PreviewAccessParameters>(`/api/preview-environments/${encoded}/access-request`);
    } catch (reason) {
      setPreparingStop(false);
      if (!sessionChanged(reason)) envAction.setError(codeOf(reason));
      return;
    }
    setPreparingStop(false);

    const outcome = await envAction.run(
      `/api/preview-environments/${encoded}/stop`,
      {
        expected_version: params.expected_version,
        expected_control_revision: params.expected_control_revision,
        expected_input_validity_revision: params.expected_input_validity_revision,
        expected_environment_revision: params.expected_environment_revision,
      },
      "POST",
      { actionKey: "stop", lockKey: stopLockKey },
    );
    if (outcome.ok) {
      hub.closePreviews();
      const nextEnv = outcome.receipt?.result.environment as HumanTestEnvironment | undefined;
      if (nextEnv) envQuery.setData(nextEnv);
      setConfirmStopEnv(false);
      envQuery.reload();
      onRefresh?.();
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* 本轮状态与核心控制条：仅保留清晰的「停止预览」与「取消本轮人测」 */}
      <div className="ch-card">
        <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <StatusBadge value={session.state} />
              {!latest && <span className="ch-code-tag">历史轮次 · 只读</span>}
              <span className="ch-code-tag">{isArtifactReview ? "产物与报告核验" : "在线预览测试"}</span>
              {session.policy.is_completion_gate && <span className="ch-code-tag">完成必过</span>}
              <span style={{ fontSize: 12, color: "var(--text-secondary)" }} title={session.tester.subject_id}>
                测试人：
                {testerDisplay ? (
                  <strong style={{ color: "var(--text-primary)" }}>{testerDisplay}</strong>
                ) : (
                  <IdChip value={session.tester.subject_id} />
                )}
              </span>
            </div>
            <span className="ch-muted" style={{ fontSize: 12 }}>
              {(isArtifactReview ? artifactReviewDescriptions : stateDescriptions)[session.state]}
            </span>
          </div>

          <div className="ch-btn-group">
            {showStopPreviewBtn && (
              <ActionButton
                size="sm"
                variant="danger"
                disabled={!canStopEnv || stoppingEnv}
                disabledReason={stopEnvDisabledReason}
                onClick={() => { envAction.clearError(); setConfirmStopEnv(true); }}
              >
                <IconClose size={12} />
                <span>{stoppingEnv ? "正在停止…" : "停止预览"}</span>
              </ActionButton>
            )}
            {controllable && (
              <ActionButton
                size="sm"
                variant="danger"
                disabled={!canCancelRound || cancelling}
                disabledReason={cancelDisabledReason}
                onClick={() => { roundAction.clearError(); setConfirmCancel(true); }}
              >
                <span>{cancelling ? "正在取消…" : "取消本轮人测"}</span>
              </ActionButton>
            )}
          </div>
        </div>

        <div className="ch-stat-strip">
          <div className="ch-stat-tile">
            <span className="ch-stat-label">本轮截止期限</span>
            <span className="ch-stat-value" style={{ fontSize: 13 }}>
              <TimeText value={session.expires_at} mode="countdown" fallback="等待就绪后计时" />
            </span>
          </div>
          <div className="ch-stat-tile">
            <span className="ch-stat-label">就绪时间</span>
            <span className="ch-stat-value" style={{ fontSize: 13 }}>
              <TimeText value={session.ready_at} />
            </span>
          </div>
          <div className="ch-stat-tile">
            <span className="ch-stat-label">最近活动</span>
            <span className="ch-stat-value" style={{ fontSize: 13 }}>
              <TimeText value={session.last_human_activity_at} />
            </span>
          </div>
        </div>

        {session.preparation_reason && (
          <Callout tone="info" title="准备进度说明">{session.preparation_reason}</Callout>
        )}

        {!assigned && controllable && (
          <Callout tone="info">
            当前登录账号不是本轮指定测试人（{testerDisplay ?? session.tester.subject_id}），仅可查阅进度；需由指定测试人操作预览并提交结论。
          </Callout>
        )}

        {!confirmCancel && roundAction.error && (
          <ErrorNotice
            code={roundAction.error}
            prefix="轮次操作失败"
            action={renderRetryButton(roundPending, roundAction.clearError, roundAction.setError, onRefresh)}
          />
        )}
      </div>

      {/* 步骤 ②：打开预览并体验 OR 核对产物与报告 */}
      {isArtifactReview ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <ArtifactReviewCard hub={hub} task={task} session={session} nav={nav} />
          {latest && assigned && active && (
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
              <span className="ch-muted" style={{ fontSize: 12 }}>连续 30 分钟无操作会触发超时提醒，必要时可续期一次。</span>
              <div className="ch-btn-group">
                <ActionButton
                  size="sm"
                  disabled={!canEnter || !active || !authorized || markingActivity}
                  disabledReason={enterReason}
                  onClick={() => { void handleMarkActivity(); }}
                >
                  {markingActivity ? "提交中…" : "标记仍在核验"}
                </ActionButton>
                <ActionButton
                  size="sm"
                  disabled={!canEnter || !active || !authorized || !!session.renewed_at || renewing}
                  disabledReason={enterReason ?? (session.renewed_at ? "本轮已续期过一次" : undefined)}
                  onClick={() => { void handleRenew(); }}
                >
                  {renewing ? "续期中…" : "延长测试时间"}
                </ActionButton>
              </div>
            </div>
          )}
        </div>
      ) : environmentId ? (
        <div className="ch-card">
          <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span className="ch-ht-step-badge" aria-hidden="true">2</span>
              <h4 className="ch-section-title">
                {environment?.preview_mode === "api_http" ? "打开接口预览并体验" : "打开预览并体验"}
              </h4>
              {environment && <StatusBadge value={environment.state} />}
              {shouldAutoPoll && <span className="ch-muted" style={{ fontSize: 12 }}>自动同步状态中</span>}
            </div>

            <div className="ch-btn-group">
              {previewRound && canOpen && (
                <ActionButton
                  size="sm"
                  variant="primary"
                  disabled={!hub.generation || !canEnter || opening}
                  disabledReason={enterReason}
                  onClick={triggerOpen}
                >
                  <IconEye size={13} />
                  <span>{opening ? "正在打开…" : openLabel}</span>
                </ActionButton>
              )}
              {previewRound && session.state === "preparing" && authorized && (
                <ActionButton
                  size="sm"
                  variant="primary"
                  disabled={!canEnter || readying}
                  disabledReason={enterReason}
                  onClick={() => { void handleConfirmReady(); }}
                >
                  {readying ? "确认中…" : "确认已进入，开始测试"}
                </ActionButton>
              )}
              {previewRound && active && authorized && (
                <>
                  <ActionButton
                    size="sm"
                    disabled={!canEnter || markingActivity}
                    disabledReason={enterReason}
                    onClick={() => { void handleMarkActivity(); }}
                  >
                    {markingActivity ? "提交中…" : "标记仍在测试"}
                  </ActionButton>
                  {!session.renewed_at && (
                    <ActionButton
                      size="sm"
                      disabled={!canEnter || renewing}
                      disabledReason={enterReason}
                      onClick={() => { void handleRenew(); }}
                    >
                      {renewing ? "续期中…" : "申请续期"}
                    </ActionButton>
                  )}
                </>
              )}
              <button
                type="button"
                className="ch-btn ch-btn-ghost ch-btn-icon"
                disabled={!session.environment_id || !canReadEnv || envQuery.loading || manualEnvRefreshing}
                onClick={handleManualEnvRefresh}
                title={envQuery.loading || manualEnvRefreshing ? "正在刷新预览状态…" : "立即刷新预览状态"}
              >
                <IconRefresh size={13} />
              </button>
            </div>
          </div>

          {envQuery.error && <ErrorNotice code={envQuery.error} prefix="读取预览环境失败" />}
          {envQuery.refreshError && (
            <ErrorNotice
              tone="warn"
              code={envQuery.refreshError}
              prefix="后台刷新预览状态失败（已保留上次状态）"
              action={(
                <button type="button" className="ch-btn ch-btn-sm" onClick={handleManualEnvRefresh}>
                  重试
                </button>
              )}
            />
          )}
          {!confirmStopEnv && !confirmResetAccess && envAction.error && (
            <ErrorNotice
              code={envAction.error}
              prefix="预览操作失败"
              action={renderRetryButton(envPending, envAction.clearError, envAction.setError, () => {
                envQuery.reload();
                onRefresh?.();
              })}
            />
          )}

          {previewRound && assigned && environment?.state === "ready" && (
            <Callout
              tone={environment.reason ? "warn" : "info"}
              action={
                authorizationId && environment.my_access !== "revoking" && (
                  environment.my_access === "expired" || environment.my_access === "redeemed"
                ) ? (
                  <ActionButton
                    size="sm"
                    disabled={!current || !assigned || revoking}
                    disabledReason={enterReason}
                    onClick={() => { envAction.clearError(); setConfirmResetAccess(true); }}
                  >
                    {revoking ? "重置中…" : "重新打开预览"}
                  </ActionButton>
                ) : undefined
              }
            >
              {environment.reason ? `预览入口当前不可用：${environment.reason}`
                : isLocalDev ? "本机开发预览已就绪，直接点击下方入口链接在浏览器中体验。"
                  : environment.my_access === "redeemed"
                    ? "已完成身份验证，请在预览窗口中体验；切回此窗口时会自动同步状态。如窗口已关闭，可点击右侧「重新打开预览」。"
                    : environment.my_access ? PREVIEW_ACCESS_HINTS[environment.my_access]
                      : canOpen ? `点击「${openLabel}」进入应用体验；切回桌面端窗口时会自动更新状态，无需手动刷新。`
                        : "当前安装未启用 Windows 独立预览窗口，请查看下方预览明细中的管理地址。"}
              {session.state === "preparing" && authorized && " 确认开始后，本轮测试将在 4 小时后到期。"}
            </Callout>
          )}

          {!environment ? (
            <Callout tone="info">
              {envQuery.loading ? "正在读取本轮预览环境状态…" : "等待预览环境就绪，系统会自动刷新状态。"}
            </Callout>
          ) : (
            <>
              <PreviewEntriesSection
                environment={environment}
                canOpen={previewRound && canOpen}
                opening={opening}
                onOpen={triggerOpen}
                openDisabledReason={enterReason}
              />

              {/* 预览运行状态、撤销明细、资源占用等技术细节折叠收纳 */}
              <details className="ch-disclosure">
                <summary>
                  <span>预览运行与访问明细</span>
                  <IconChevronDown size={13} />
                </summary>
                <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                  <div className="ch-checklist">
                    <div className="ch-check-row">
                      <span className="ch-muted">预览类型</span>
                      <span>{PREVIEW_MODE_LABELS[environment.preview_mode]} · 入口 {environment.entry_service}</span>
                    </div>
                    {environment.preview_mode === "api_http" && (
                      <div className="ch-check-row">
                        <span className="ch-muted">接口入口路径</span>
                        <span>
                          {environment.docs_path ? "文档" : "调试页"} <span className="ch-code-inline">{environment.docs_path ?? "/"}</span>
                          {" · "}健康检查 <span className="ch-code-inline">{environment.health_path}</span>
                        </span>
                      </div>
                    )}
                    <div className="ch-check-row">
                      <span className="ch-muted">实际运行修订</span>
                      <span>
                        {environment.actual_revision
                          ? <span className="ch-code-inline">{environment.actual_revision}</span>
                          : <StatusBadge value="pending" label="尚未确认" />}
                      </span>
                    </div>
                    <div className="ch-check-row">
                      <span className="ch-muted">环境期限</span>
                      <TimeText value={environment.expires_at} mode="countdown" />
                    </div>
                    <div className="ch-check-row">
                      <span className="ch-muted">当前访问授权</span>
                      <IdChip value={environment.my_authorization_id} />
                    </div>
                    <div className="ch-check-row">
                      <span className="ch-muted">资源占用</span>
                      <IdChip value={environment.resource_reservation_id} />
                    </div>
                    <div className="ch-check-row">
                      <span className="ch-muted">代理撤销确认</span>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
                        {revocations.length === 0 ? (
                          <span className="ch-muted">暂无撤销记录</span>
                        ) : (
                          <>
                            <StatusBadge value={proxiesClosed ? "effective" : "pending"} label={proxiesClosed ? "已确认断开" : "待确认"} />
                            {revocations.map((val, idx) => (
                              <StatusBadge key={`${val}-${idx}`} value={val} label={PREVIEW_REVOCATION_STATES[val] ?? `待确认 · ${val}`} />
                            ))}
                          </>
                        )}
                      </div>
                    </div>
                    {environment.reason && (
                      <div className="ch-check-row">
                        <span className="ch-muted">环境原因</span>
                        <span>{environment.reason}</span>
                      </div>
                    )}
                  </div>

                  {environment.management_start_url && (
                    <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 12 }}>
                      <span className="ch-muted">管理端查询地址：</span>
                      <IdChip value={environment.management_start_url} full />
                    </div>
                  )}
                </div>
              </details>
            </>
          )}
        </div>
      ) : controllable && (
        <Callout tone="warn">本轮未部署在线预览。若任务策略允许，可在下方直接填写跳过原因并提交；或取消本轮，待预览可用后重新开启。</Callout>
      )}

      {/* 步骤 ③：提交测试结论 OR 展示已提交结论 */}
      {session.conclusion ? (
        <div className="ch-card">
          <div className="ch-section-head">
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span className="ch-ht-step-badge" aria-hidden="true">3</span>
              <h4 className="ch-section-title">已提交的人工测试结论</h4>
            </div>
            <StatusBadge value={session.conclusion.conclusion} label={conclusionLabels[session.conclusion.conclusion]} />
          </div>
          <KeyValueGrid
            items={[
              {
                label: "结论提交人",
                value: concludedByDisplay
                  ? <strong title={session.conclusion.concluded_by.subject_id}>{concludedByDisplay}</strong>
                  : <IdChip value={session.conclusion.concluded_by.subject_id} />,
              },
              { label: "提交时间", value: <TimeText value={session.conclusion.concluded_at_utc} /> },
              ...(session.conclusion.skip_reason ? [{ label: "跳过原因", value: session.conclusion.skip_reason }] : []),
              ...(session.feedback?.summary ? [{ label: "反馈摘要", value: session.feedback.summary }] : []),
              ...(session.feedback?.steps ? [{ label: "复现步骤", value: session.feedback.steps }] : []),
              ...(session.feedback?.expected ? [{ label: "预期结果", value: session.feedback.expected }] : []),
              ...(session.feedback?.actual ? [{ label: "实际结果", value: session.feedback.actual }] : []),
            ]}
          />
        </div>
      ) : latest && assigned && (controllable || session.policy.skip_allowed) && (
        <HumanTestConclusionForm
          hub={hub}
          route={route}
          guard={guard}
          session={session}
          taskId={task.task_id}
          current={current}
          assigned={assigned}
          active={active && authorized}
          onSubmitted={onRefresh}
        />
      )}

      {/* 底部折叠区：轮次技术信息与输入绑定清单 */}
      <details className="ch-disclosure">
        <summary>
          <span>轮次技术信息与输入绑定</span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-disclosure-body">
          <KeyValueGrid
            items={[
              { label: "测试轮次 ID", value: <IdChip value={session.round_id} /> },
              { label: "测试会话 ID", value: <IdChip value={session.session_id} /> },
              { label: "候选版本", value: <IdChip value={session.candidate_id} /> },
              { label: "初始期限（+4h）", value: <TimeText value={deadlineAfter(session.ready_at, 4)} /> },
              { label: "最长期限（+6h）", value: <TimeText value={deadlineAfter(session.ready_at, 6)} mode="countdown" /> },
              { label: "空闲提醒时间", value: <TimeText value={session.idle_warning_at} /> },
              { label: "续期记录", value: <TimeText value={session.renewed_at} fallback="未续期" /> },
              ...(session.verification_report_id ? [{ label: "验收报告", value: <IdChip value={session.verification_report_id} /> }] : []),
              ...(session.build_operation_id ? [{ label: "构建操作", value: <IdChip value={session.build_operation_id} /> }] : []),
              ...(!isArtifactReview ? [{ label: "环境实例", value: <IdChip value={session.environment_id} /> }] : []),
              { label: "输入集修订", value: session.final_input_set_ref.revision },
              { label: "测试配置 / 数据集 / 策略", value: `${session.test_config_ref.revision} / ${session.dataset_ref.revision} / ${session.policy_ref.revision}` },
              { label: "会话与任务版本", value: `会话 r${session.revision} · 任务 v${session.task_version} · 控制 r${session.control_revision} · 输入 r${session.input_validity_revision}` },
            ]}
          />
        </div>
      </details>

      {/* 高危确认弹窗 1：停止预览 */}
      <ConfirmDialog
        open={confirmStopEnv}
        title="确认停止预览？"
        confirmLabel="确认停止预览"
        danger
        busy={stoppingEnv}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              确定停止当前预览环境（<span className="ch-code-inline">{environmentId}</span>）？已打开的预览窗口会立即关闭，并释放占用的预览资源。
            </p>
            {envAction.error && (
              <ErrorNotice
                code={envAction.error}
                prefix="停止预览失败"
                action={renderRetryButton(envPending, envAction.clearError, envAction.setError, () => {
                  setConfirmStopEnv(false);
                  envQuery.reload();
                  onRefresh?.();
                })}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (!stoppingEnv) {
            envAction.clearError();
            setConfirmStopEnv(false);
          }
        }}
        onConfirm={() => { void handleStopEnvironment(); }}
      />

      {/* 高危确认弹窗 2：取消本轮人测 */}
      <ConfirmDialog
        open={confirmCancel}
        title="确认取消本轮人工测试？"
        confirmLabel="确认取消本轮人测"
        danger
        busy={cancelling}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              确定取消本轮人工测试（<span className="ch-code-inline">{session.round_id}</span>）？将结束当前测试轮次并自动停止和释放关联的预览资源。
            </p>
            {roundAction.error && (
              <ErrorNotice
                code={roundAction.error}
                prefix="取消本轮人测失败"
                action={renderRetryButton(roundPending, roundAction.clearError, roundAction.setError, () => {
                  setConfirmCancel(false);
                  onRefresh?.();
                })}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (!cancelling) {
            roundAction.clearError();
            setConfirmCancel(false);
          }
        }}
        onConfirm={() => { void handleCancelRound(); }}
      />

      {/* 辅助确认弹窗：重新打开预览前重置旧授权 */}
      <ConfirmDialog
        open={confirmResetAccess}
        title="重置旧访问授权以重新打开预览？"
        confirmLabel="重置并准备重开"
        danger={false}
        busy={revoking}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              将先撤销旧的预览访问授权并关闭旧窗口，等待代理确认断开后即可重新点击「{openLabel || "打开隔离预览"}」。
            </p>
            {envAction.error && (
              <ErrorNotice
                code={envAction.error}
                prefix="重置预览访问失败"
                action={renderRetryButton(envPending, envAction.clearError, envAction.setError, () => {
                  setConfirmResetAccess(false);
                  envQuery.reload();
                  onRefresh?.();
                })}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (!revoking) {
            envAction.clearError();
            setConfirmResetAccess(false);
          }
        }}
        onConfirm={() => { void handleRevokeAccess(); }}
      />
    </div>
  );
}
