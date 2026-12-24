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
  previewOpenLabel, stopPreviewEnvironment,
} from "./lib/preview";
import type { HumanTestEnvironment, HumanTestSession, Task } from "./types";
import type { Hub } from "./useHub";

const stateDescriptions: Record<HumanTestSession["state"], string> = {
  preparing: "环境准备中或排队等待资源",
  awaiting_human: "环境已就绪，等待指定测试者进入",
  testing: "人工测试进行中",
  completed: "已记录最终人工结论",
  expired: "已到期",
  cancelled: "已取消",
};

const artifactReviewDescriptions: Record<HumanTestSession["state"], string> = {
  preparing: "正在准备产物核验",
  awaiting_human: "产物与验证报告已就绪，等待指定测试者核验",
  testing: "产物核验进行中",
  completed: "已记录最终核验结论",
  expired: "已到期",
  cancelled: "已取消",
};

const conclusionLabels = {
  passed: "通过",
  changes_requested: "需要修改",
  skipped: "跳过 · 未完成人工验证",
};

const sessionPath = (id: string) => `/api/human-tests/${encodeURIComponent(id)}`;
const taskGuard = (task: Task) => ({
  expected_version: task.version,
  expected_control_revision: task.control_revision,
  expected_input_validity_revision: task.input_validity_revision,
});
const deadlineAfter = (ready: string | null, hours: number) =>
  ready ? new Date(Date.parse(ready) + hours * 3600000).toISOString() : null;

export function HumanTestRound({
  hub,
  task,
  nav,
  session,
  latest,
  fresh,
}: {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  session: HumanTestSession;
  latest: boolean;
  fresh: boolean;
}) {
  const isArtifactReview = session.verification_mode === "artifact_review";
  const [observedEnvironment, setEnvironment] = useState<{ scope: string; value: HumanTestEnvironment } | null>(null);
  const [environmentError, setEnvironmentError] = useState("");
  const [loading, setLoading] = useState(false);
  const [opening, setOpening] = useState(false);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [confirmStopEnv, setConfirmStopEnv] = useState(false);
  const [stoppingEnv, setStoppingEnv] = useState(false);
  const query = useRef(0);
  const environmentId = session.environment_id;
  const scope = JSON.stringify([
    hub.identity?.session_id,
    hub.previewRevision,
    session.session_id,
    session.revision,
    session.environment_id,
  ]);
  const environment = observedEnvironment?.scope === scope ? observedEnvironment.value : null;
  const scopeRef = useRef(scope);
  scopeRef.current = scope;

  const loadEnvironment = () => {
    if (!environmentId || isArtifactReview) return;
    const req = ++query.current;
    setLoading(true);
    void hub.query<HumanTestEnvironment>(
      `/api/preview-environments/${encodeURIComponent(environmentId)}`,
      () => scopeRef.current === scope && query.current === req,
    ).then(value => {
      if (scopeRef.current === scope && query.current === req) {
        setEnvironment({ scope, value });
        setEnvironmentError("");
      }
    }).catch(reason => {
      if (scopeRef.current === scope && query.current === req && !sessionChanged(reason)) {
        setEnvironmentError(codeOf(reason));
      }
    }).finally(() => {
      if (scopeRef.current === scope && query.current === req) setLoading(false);
    });
  };

  useEffect(() => {
    setEnvironment(null); setEnvironmentError(""); setLoading(false); setOpening(false);
    if (hub.connection === "live") loadEnvironment();
    return () => { ++query.current; };
  }, [scope, hub.connection]);

  const assigned = hub.identity?.user_id === session.tester.subject_id;
  const current = latest && fresh && hub.writable && task.version >= session.task_version;
  const active = session.state === "awaiting_human" || session.state === "testing";
  const controllable = session.state === "preparing" || active;
  const previewRound = !isArtifactReview && latest && controllable;

  // Strict security invariant: close preview windows whenever leaving or changing active preview round.
  useLayoutEffect(() => {
    if (previewRound) return () => hub.closePreviews();
  }, [session.session_id, environmentId, previewRound]);

  const guard = { ...taskGuard(task), expected_session_revision: session.revision };
  const route = sessionPath(session.session_id);
  const canEnter = current && assigned && hub.can("human_test.enter");
  const enterReason = !latest ? "历史轮次仅支持只读查阅"
    : !fresh ? "人测列表尚未刷新到当前快照版本"
      : !assigned ? "仅指定测试者可执行此操作"
        : hub.whyCannot("human_test.enter");
  const isLocalDev = environment?.client_route === "local_dev_browser";
  const authorized = isArtifactReview
    ? active
    : environment?.state === "ready" && !environment.reason && !environmentError
      && (environment.my_access === "redeemed"
        || (isLocalDev && (!environment.my_access || environment.my_access === "pending_redemption")));
  const openLabel = environment ? previewOpenLabel(environment.preview_mode) : "";
  const authorizationId = environment?.my_authorization_id;
  const canOpen = environment?.state === "ready" && !environment.reason && !authorizationId
    && environment.client_route === "tauri_windows_webview2";

  const triggerOpen = () => {
    if (!environmentId || !hub.generation || !canEnter || opening) return;
    const expectedScope = scope;
    setOpening(true);
    void hub.openPreview(environmentId, hub.previewRevision)
      .catch(reason => {
        if (scopeRef.current === expectedScope && !sessionChanged(reason)) setEnvironmentError(codeOf(reason));
      }).finally(() => {
        if (scopeRef.current === expectedScope) setOpening(false);
      });
  };

  const revocations = environment?.revocation_status ? environment.revocation_status.split(",").filter(Boolean) : [];
  const proxiesClosed = revocations.length > 0 && revocations.every(v => v === "effective" || v === "effective_late");
  const canStopEnv = !!environmentId && hub.writable && hub.can("operation.stop") && hub.can("resource.read");
  const stopEnvDisabledReason = hub.whyCannot("operation.stop") ?? hub.whyCannot("resource.read");

  const handleStopEnvironment = async () => {
    if (!environmentId || stoppingEnv) return;
    setConfirmStopEnv(false);
    setStoppingEnv(true);
    setEnvironmentError("");
    const result = await stopPreviewEnvironment(hub, environmentId);
    setStoppingEnv(false);
    if (scopeRef.current !== scope) return;
    if (result.ok) {
      if (result.environment) setEnvironment({ scope, value: result.environment });
      loadEnvironment();
    } else if (result.error) {
      setEnvironmentError(result.error);
    }
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Layer 1: Round Progress & Deadlines */}
      <div className="ch-card">
        <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <strong style={{ fontSize: 14 }}>轮次进度与控制</strong>
              <StatusBadge value={session.state} />
              {!latest && <span className="ch-code-tag">历史轮次 · 只读</span>}
              <span className="ch-code-tag">完成条件：{session.policy.is_completion_gate ? "必需" : "非必需"}</span>
              <span className="ch-code-tag">允许跳过：{session.policy.skip_allowed ? "是" : "否"}</span>
              <span className="ch-code-tag">{isArtifactReview ? "方式：产物与报告核验" : "方式：在线预览"}</span>
            </div>
            <span className="ch-muted">
              {(isArtifactReview ? artifactReviewDescriptions : stateDescriptions)[session.state]}
            </span>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
            <IdChip value={session.round_id} label="轮次" />
            <IdChip value={session.tester.subject_id} label="测试者" />
          </div>
        </div>

        <div className="ch-stat-strip">
          <div className="ch-stat-tile">
            <span className="ch-stat-label">当前期限</span>
            <span className="ch-stat-value" style={{ fontSize: 13 }}>
              <TimeText value={session.expires_at} mode="countdown" fallback="尚未开始计时" />
            </span>
          </div>
          <div className="ch-stat-tile">
            <span className="ch-stat-label">就绪时间</span>
            <span className="ch-stat-value" style={{ fontSize: 13 }}><TimeText value={session.ready_at} /></span>
          </div>
          <div className="ch-stat-tile">
            <span className="ch-stat-label">最近操作时间</span>
            <span className="ch-stat-value" style={{ fontSize: 13 }}><TimeText value={session.last_human_activity_at} /></span>
          </div>
          <div className="ch-stat-tile">
            <span className="ch-stat-label">最长期限（+6h）</span>
            <span className="ch-stat-value" style={{ fontSize: 13 }}>
              <TimeText value={deadlineAfter(session.ready_at, 6)} mode="countdown" />
            </span>
          </div>
        </div>

        <KeyValueGrid
          items={[
            { label: "初始期限（+4h）", value: <TimeText value={deadlineAfter(session.ready_at, 4)} /> },
            { label: "空闲提醒时间", value: <TimeText value={session.idle_warning_at} /> },
            { label: "续期记录", value: <TimeText value={session.renewed_at} fallback="未续期" /> },
            ...(session.preparation_reason ? [{ label: "准备/排队原因", value: session.preparation_reason }] : []),
          ]}
        />

        {!assigned && (
          <Callout tone="info">
            {isArtifactReview
              ? "仅指定测试者可以记录活动、续期或提交核验结论。"
              : "仅指定测试者可以打开预览、记录活动、续期或提交结论。"}
          </Callout>
        )}

        <div className="ch-btn-group">
          <ActionButton
            size="sm"
            disabled={!canEnter || !active || !authorized}
            disabledReason={enterReason ?? (!active ? "当前轮次不在测试中" : !authorized ? "请先核对预览访问状态" : undefined)}
            onClick={() => { void hub.command(`${route}/activity`, guard); }}
          >
            {isArtifactReview ? "标记仍在核验" : "标记仍在测试"}
          </ActionButton>
          <ActionButton
            size="sm"
            disabled={!canEnter || !active || !authorized || !!session.renewed_at}
            disabledReason={enterReason ?? (session.renewed_at ? "本轮已使用过续期机会" : !active ? "当前轮次不在测试中" : !authorized ? "请先核对预览访问状态" : undefined)}
            onClick={() => { void hub.command(`${route}/renew`, guard); }}
          >
            申请一次续期
          </ActionButton>
          {!isArtifactReview && (
            <ActionButton
              size="sm"
              disabled={!canEnter || !controllable}
              disabledReason={enterReason ?? (!controllable ? "当前轮次已结束" : undefined)}
              onClick={() => { void hub.command(`${route}/yield`, guard); }}
            >
              让出资源
            </ActionButton>
          )}
          <ActionButton
            size="sm"
            variant="danger"
            disabled={!current || !controllable || !(canEnter || hub.can("task.command"))}
            disabledReason={!controllable ? "当前轮次已结束" : enterReason ?? hub.whyCannot("task.command")}
            onClick={() => setConfirmCancel(true)}
          >
            取消人测
          </ActionButton>
        </div>

        <p className="ch-muted">
          连续 30 分钟无操作将超时提醒。
        </p>
      </div>

      {/* Layer 2: Artifact Review OR Live Preview Environment */}
      {isArtifactReview ? (
        <ArtifactReviewCard hub={hub} task={task} session={session} nav={nav} />
      ) : environmentId ? <div className="ch-card">
        <div className="ch-section-head">
          <div>
            <h4 className="ch-section-title">
              {environment?.preview_mode === "api_http" ? "API 接口预览与访问状态" : "隔离预览与访问状态"}
            </h4>
          </div>
          <div className="ch-btn-group">
            <ActionButton
              size="sm"
              disabled={!session.environment_id || !hub.can("resource.read") || loading}
              disabledReason={!session.environment_id ? "本轮尚未分配环境实例" : hub.whyCannot("resource.read")}
              onClick={loadEnvironment}
            >
              <IconRefresh size={12} />
              <span>{loading ? "查询中…" : "刷新环境与访问状态"}</span>
            </ActionButton>
            {previewRound && canOpen && (
              <ActionButton
                size="sm"
                variant="primary"
                disabled={!hub.generation || !canEnter || opening}
                disabledReason={enterReason}
                onClick={triggerOpen}
              >
                <IconEye size={13} />
                <span>{opening ? "正在打开预览…" : openLabel}</span>
              </ActionButton>
            )}
            {previewRound && session.state === "preparing" && authorized && (
              <ActionButton size="sm" variant="primary" disabled={!canEnter || loading}
                disabledReason={enterReason} onClick={() => { void hub.command(`${route}/ready`, guard); }}>
                确认已进入，开始测试
              </ActionButton>
            )}
            {previewRound && authorizationId && environment?.my_access !== "revoking" && (
              <ActionButton size="sm" disabled={!current || !assigned || loading}
                onClick={() => {
                  void hub.command(`/api/preview-authorizations/${encodeURIComponent(authorizationId)}/revoke`, {})
                    .then(result => {
                      if (result.ok && scopeRef.current === scope) hub.closePreviews();
                    });
                }}>
                撤销本次访问
              </ActionButton>
            )}
            {environment?.state !== "stopped" && environment?.state !== "stopping" && (
              <ActionButton
                size="sm"
                variant="danger"
                disabled={!canStopEnv || stoppingEnv}
                disabledReason={stopEnvDisabledReason}
                onClick={() => setConfirmStopEnv(true)}
              >
                <IconClose size={12} />
                <span>{stoppingEnv ? "正在停止…" : "停止预览环境"}</span>
              </ActionButton>
            )}
          </div>
        </div>

        {environmentError && <ErrorNotice code={environmentError} prefix="预览操作失败" />}
        {previewRound && assigned && environment?.state === "ready" && (
          <Callout tone={environment.reason ? "warn" : "info"}>
            {environment.reason ? "预览入口当前不可用，请核对下方原因。"
              : isLocalDev ? "本机开发预览已就绪，可直接点击下方入口链接在浏览器中测试应用。"
                : environment.my_access ? PREVIEW_ACCESS_HINTS[environment.my_access]
                  : canOpen ? `点击「${openLabel}」，在新窗口验证身份并进入应用。然后返回此处刷新访问状态。`
                    : "当前安装未启用 Windows 独立预览窗口。请使用已登记的客户端访问下方管理地址。"}
            {session.state === "preparing" && authorized && " 确认开始后，本轮测试将在 4 小时后到期。"}
          </Callout>
        )}

        {!environment ? (
          <Callout tone="info">
            {loading ? "正在核对本轮实际运行环境…" : "请刷新环境，核对实际运行版本和访问撤销状态。"}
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
            <div className="ch-checklist">
              <div className="ch-check-row">
                <span className="ch-muted">环境运行状态</span>
                <StatusBadge value={environment.state} />
              </div>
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
                <span className="ch-muted">资源占用</span>
                <IdChip value={environment.resource_reservation_id} />
              </div>
              <div className="ch-check-row">
                <span className="ch-muted">环境期限</span>
                <TimeText value={environment.expires_at} mode="countdown" />
              </div>
              <div className="ch-check-row">
                <span className="ch-muted">撤销请求状态</span>
                <StatusBadge value={revocations.length > 0 ? "accepted" : "pending"} label={revocations.length > 0 ? "已请求撤销" : "暂无撤销记录"} />
              </div>
              <div className="ch-check-row">
                <span className="ch-muted">全部相关代理断开确认</span>
                <StatusBadge value={proxiesClosed ? "effective" : "pending"} label={proxiesClosed ? "已确认（已请求撤销的授权）" : "待确认"} />
              </div>
              <div className="ch-check-row">
                <span className="ch-muted">逐项撤销状态</span>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
                  {revocations.length === 0 ? (
                    <span className="ch-muted">尚未取得</span>
                  ) : (
                    revocations.map((val, idx) => (
                      <StatusBadge key={`${val}-${idx}`} value={val} label={PREVIEW_REVOCATION_STATES[val] ?? `待确认 · ${val}`} />
                    ))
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
                <span className="ch-muted">受信管理端资源查询地址：</span>
                <IdChip value={environment.management_start_url} full />
              </div>
            )}
          </>
        )}
      </div> : controllable && (
        <Callout tone="warn">本轮未部署应用。若策略允许，可填写跳过原因并提交。也可取消本轮，待预览可用后重新开启。</Callout>
      )}

      {/* Layer 3: Collapsible Fixed Input Baseline */}
      <details className="ch-disclosure">
        <summary>
          <span>版本与输入绑定清单（候选版本 · 输入集 · 配置 · 数据集 · 策略）</span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-disclosure-body">
          <KeyValueGrid
            items={[
              { label: "测试 Session", value: <IdChip value={session.session_id} /> },
              { label: "候选版本", value: <IdChip value={session.candidate_id} /> },
              { label: "候选记录版本", value: session.candidate_ref.revision },
              ...(session.verification_report_id ? [{ label: "验收报告", value: <IdChip value={session.verification_report_id} /> }] : []),
              ...(session.build_operation_id ? [{ label: "构建操作", value: <IdChip value={session.build_operation_id} /> }] : []),
              { label: "输入集修订", value: session.final_input_set_ref.revision },
              { label: "测试配置修订", value: session.test_config_ref.revision },
              { label: "数据集修订", value: session.dataset_ref.revision },
              { label: "策略修订", value: session.policy_ref.revision },
              ...(!isArtifactReview ? [{ label: "环境实例", value: <IdChip value={session.environment_id} /> }] : []),
              { label: "会话修订", value: `r${session.revision}` },
              { label: "绑定 Task 版本", value: `v${session.task_version}` },
              { label: "绑定控制修订", value: `r${session.control_revision}` },
              { label: "绑定输入修订", value: `r${session.input_validity_revision}` },
            ]}
          />
        </div>
      </details>

      {session.conclusion ? (
        <div className="ch-card">
          <div className="ch-section-head">
            <h4 className="ch-section-title">已记录的人工测试结论</h4>
            <StatusBadge value={session.conclusion.conclusion} label={conclusionLabels[session.conclusion.conclusion]} />
          </div>
          <KeyValueGrid
            items={[
              { label: "结论提交者", value: <IdChip value={session.conclusion.concluded_by.subject_id} /> },
              { label: "提交时间", value: <TimeText value={session.conclusion.concluded_at_utc} /> },
              ...(session.conclusion.skip_reason ? [{ label: "跳过原因", value: session.conclusion.skip_reason }] : []),
              ...(session.feedback?.summary ? [{ label: "反馈摘要", value: session.feedback.summary }] : []),
              ...(session.feedback?.steps ? [{ label: "操作步骤", value: session.feedback.steps }] : []),
              ...(session.feedback?.expected ? [{ label: "预期结果", value: session.feedback.expected }] : []),
              ...(session.feedback?.actual ? [{ label: "实际结果", value: session.feedback.actual }] : []),
            ]}
          />
        </div>
      ) : latest && assigned && (controllable || session.policy.skip_allowed) && (
        <HumanTestConclusionForm
          hub={hub} route={route} guard={guard} session={session}
          current={current} assigned={assigned} active={active && authorized}
        />
      )}

      <ConfirmDialog
        open={confirmCancel}
        title="确认取消本轮人工测试？"
        confirmLabel="确认取消人测"
        busy={hub.busy}
        description={
          <p style={{ margin: 0 }}>确定取消本轮人工测试（<span className="ch-code-inline">{session.round_id}</span>）？</p>
        }
        onCancel={() => setConfirmCancel(false)}
        onConfirm={() => {
          setConfirmCancel(false);
          void hub.command(`${route}/cancel`, guard);
        }}
      />

      <ConfirmDialog
        open={confirmStopEnv}
        title="确认手动停止该预览环境？"
        confirmLabel="确认停止预览环境"
        busy={stoppingEnv}
        description={
          <p style={{ margin: 0 }}>
            确定停止预览环境 <span className="ch-code-inline">{environmentId}</span>？将关闭预览窗口并释放资源。
          </p>
        }
        onCancel={() => setConfirmStopEnv(false)}
        onConfirm={() => void handleStopEnvironment()}
      />
    </div>
  );
}
