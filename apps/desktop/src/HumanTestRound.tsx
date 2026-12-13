import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { HumanTestConclusionForm } from "./components/HumanTestConclusionForm";
import { IconChevronDown, IconEye, IconRefresh } from "./components/Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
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

const conclusionLabels = {
  passed: "通过",
  changes_requested: "需要修改",
  skipped: "跳过 · 未完成人工验证",
};

const revocationStates: Record<string, string> = {
  effective: "已确认",
  effective_late: "已确认 · 超时后完成",
  pending: "待确认",
  pending_time_unknown: "待确认 · 时间未知",
  timed_out: "待确认 · 已超时",
};

const accessHints = {
  pending_redemption: "请在隔离窗口完成身份验证，然后刷新访问状态。",
  redeemed: "已完成身份验证。请在隔离窗口点击「进入应用预览」。若窗口已关闭，请先撤销本次访问，再重新打开。",
  expired: "本次访问已过期，请先撤销原授权，等代理确认断开后再重新打开。",
  revoking: "已请求撤销。请刷新环境，等代理确认断开后再重新打开。",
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
  session,
  latest,
  fresh,
}: {
  hub: Hub;
  task: Task;
  session: HumanTestSession;
  latest: boolean;
  fresh: boolean;
}) {
  const [observedEnvironment, setEnvironment] = useState<{ scope: string; value: HumanTestEnvironment } | null>(null);
  const [environmentError, setEnvironmentError] = useState("");
  const [loading, setLoading] = useState(false);
  const [opening, setOpening] = useState(false);
  const [confirmCancel, setConfirmCancel] = useState(false);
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
    if (!environmentId) return;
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
  const previewRound = latest && controllable;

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
  const authorized = environment?.state === "ready" && !environment.reason
    && environment.my_access === "redeemed" && !environmentError;
  const authorizationId = environment?.my_authorization_id;
  const canOpen = environment?.state === "ready" && !environment.reason && !authorizationId
    && environment.client_route === "tauri_windows_webview2";

  const revocations = environment?.revocation_status ? environment.revocation_status.split(",").filter(Boolean) : [];
  const proxiesClosed = revocations.length > 0 && revocations.every(v => v === "effective" || v === "effective_late");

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
              <span className="ch-code-tag">完成门槛：{session.policy.is_completion_gate ? "纳入" : "不纳入"}</span>
              <span className="ch-code-tag">允许跳过：{session.policy.skip_allowed ? "是" : "否"}</span>
            </div>
            <span className="ch-muted">{stateDescriptions[session.state]}</span>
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
            <span className="ch-stat-label">最近人类活动</span>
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
          <Callout tone="info">仅指定测试者可以打开预览、记录活动、续期或提交结论。</Callout>
        )}

        <div className="ch-btn-group">
          <ActionButton
            size="sm"
            disabled={!canEnter || !active || !authorized}
            disabledReason={enterReason ?? (!active ? "请先开始本轮测试" : !authorized ? "请先核对预览访问状态" : undefined)}
            onClick={() => { void hub.command(`${route}/activity`, guard); }}
          >
            记录实际人类活动
          </ActionButton>
          <ActionButton
            size="sm"
            disabled={!canEnter || !active || !authorized || !!session.renewed_at}
            disabledReason={enterReason ?? (session.renewed_at ? "本轮已使用过续期机会" : !active ? "请先开始本轮测试" : !authorized ? "请先核对预览访问状态" : undefined)}
            onClick={() => { void hub.command(`${route}/renew`, guard); }}
          >
            申请一次续期
          </ActionButton>
          <ActionButton
            size="sm"
            disabled={!canEnter || !controllable}
            disabledReason={enterReason ?? (!controllable ? "当前轮次已结束" : undefined)}
            onClick={() => { void hub.command(`${route}/yield`, guard); }}
          >
            让出资源
          </ActionButton>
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
          连续 30 分钟无有效人类活动将触发提醒（宽限 5 分钟，自动探测不计入活动）。让出或取消不代表访问撤销与物理进程停止已确认。
        </p>
      </div>

      {/* Layer 2: Environment & Revocation Checklist */}
      {environmentId ? <div className="ch-card">
        <div className="ch-section-head">
          <div>
            <h4 className="ch-section-title">隔离预览与访问状态</h4>
            <span className="ch-muted">本机窗口关闭和临时目录清理结果显示在顶部。代理断开情况需单独核对。</span>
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
                onClick={() => {
                  const expectedScope = scope;
                  setOpening(true);
                  void hub.openPreview(environmentId, hub.previewRevision)
                    .catch(reason => {
                      if (scopeRef.current === expectedScope && !sessionChanged(reason)) setEnvironmentError(codeOf(reason));
                    }).finally(() => {
                      if (scopeRef.current === expectedScope) setOpening(false);
                    });
                }}
              >
                <IconEye size={13} />
                <span>{opening ? "正在打开预览…" : "打开隔离预览"}</span>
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
          </div>
        </div>

        {environmentError && <ErrorNotice code={environmentError} prefix="预览操作失败" />}
        {previewRound && assigned && environment?.state === "ready" && (
          <Callout tone={environment.reason ? "warn" : "info"}>
            {environment.reason ? "预览入口当前不可用，请核对下方原因。"
              : environment.my_access ? accessHints[environment.my_access]
                : canOpen ? "打开隔离预览，在新窗口验证身份并进入应用。然后返回此处刷新访问状态。"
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
            <div className="ch-checklist">
              <div className="ch-check-row">
                <span className="ch-muted">环境运行状态</span>
                <StatusBadge value={environment.state} />
              </div>
              <div className="ch-check-row">
                <span className="ch-muted">实际运行修订</span>
                <span>
                  {environment.actual_revision
                    ? <span className="ch-code-inline">{environment.actual_revision}</span>
                    : <StatusBadge value="pending" label="尚未确认" />}
                </span>
              </div>
              <div className="ch-check-row">
                <span className="ch-muted">资源占账</span>
                <IdChip value={environment.resource_reservation_id} />
              </div>
              <div className="ch-check-row">
                <span className="ch-muted">环境期限</span>
                <TimeText value={environment.expires_at} mode="countdown" />
              </div>
              <div className="ch-check-row">
                <span className="ch-muted">撤销请求事实</span>
                <StatusBadge value={revocations.length > 0 ? "accepted" : "pending"} label={revocations.length > 0 ? "已请求撤销" : "暂无撤销记录"} />
              </div>
              <div className="ch-check-row">
                <span className="ch-muted">全部相关代理断开确认</span>
                <StatusBadge value={proxiesClosed ? "effective" : "pending"} label={proxiesClosed ? "已确认（已请求撤销的授权）" : "待确认"} />
              </div>
              <div className="ch-check-row">
                <span className="ch-muted">逐项撤销证据</span>
                <div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
                  {revocations.length === 0 ? (
                    <span className="ch-muted">尚未取得</span>
                  ) : (
                    revocations.map((val, idx) => (
                      <StatusBadge key={`${val}-${idx}`} value={val} label={revocationStates[val] ?? `待确认 · ${val}`} />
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
          <span>固定输入与版本绑定基线（候选 · 输入集 · 配置 · 数据集 · 策略）</span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-disclosure-body">
          <KeyValueGrid
            items={[
              { label: "测试 Session", value: <IdChip value={session.session_id} /> },
              { label: "固定候选", value: <IdChip value={session.candidate_id} /> },
              { label: "候选修订", value: session.candidate_ref.revision },
              { label: "固定输入修订", value: session.final_input_set_ref.revision },
              { label: "测试配置修订", value: session.test_config_ref.revision },
              { label: "数据集修订", value: session.dataset_ref.revision },
              { label: "策略修订", value: session.policy_ref.revision },
              { label: "环境实例", value: <IdChip value={session.environment_id} /> },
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
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>即将向服务端提交取消轮次 <span className="ch-code-inline">{session.round_id}</span> 的命令。</p>
            <p className="ch-muted">取消请求不等于代理断开或环境停止已确认；提交后仍须显式查询环境与撤销证据。</p>
          </div>
        }
        onCancel={() => setConfirmCancel(false)}
        onConfirm={() => {
          setConfirmCancel(false);
          void hub.command(`${route}/cancel`, guard);
        }}
      />
    </div>
  );
}
