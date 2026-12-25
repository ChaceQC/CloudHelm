import { useEffect, useMemo, useState } from "react";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { IconPlay, IconRefresh } from "./components/Icons";
import { ActionButton, Callout, EmptyState, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./components/Primitives";
import { formatDuration, formatLocalTime, shortenId } from "./lib/format";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import type {
  ActionsOperation, ActionsResultReason, ActionsRunConclusion, ActionsRunStatus,
  ActionsTarget, Json, PendingCommand, Project, ProjectActionsView,
} from "./types";
import type { CommandOutcome, Hub } from "./useHub";

const states = { matched: "已关联", unverified: "缺少依据", rejected: "触发被拒绝", manual_review: "需人工核对" };
const reasons: Record<ActionsResultReason, string> = {
  matched: "已核对运行与目标",
  read_credential: "Hub 的只读凭据不可用，请联系管理员。",
  dispatch_credential: "Hub 的触发凭据不可用，请联系管理员。",
  tag_unavailable: "无法读取目标标签，请核对标签和读取权限。",
  tag_mismatch: "标签没有直接指向批准的提交。",
  ref_unavailable: "无法读取目标分支或标签，请核对引用名称和读取权限。",
  ref_mismatch: "目标分支或标签未指向批准的提交。",
  dispatch_refused: "GitHub 拒绝了触发请求，请核对工作流配置和权限。",
  lookup_failed: "未能查询运行列表。",
  lookup_limit: "运行列表不完整，无法确定唯一的运行。",
  multiple_runs: "多条运行使用了相同的关联编号。",
  missing_run: "没有找到对应的运行。",
  run_unavailable: "无法读取该次运行，请核对 run ID 和读取权限。",
  run_mismatch: "运行记录与原目标或关联信息不一致，请核对仓库、工作流、提交和运行编号。",
};
const progress: Record<ActionsRunStatus, string> = {
  queued: "已排队", in_progress: "运行中", completed: "已结束", waiting: "等待中", requested: "已请求", pending: "待处理",
};
const conclusions: Record<ActionsRunConclusion, string> = {
  action_required: "需要处理", cancelled: "已取消", failure: "失败", neutral: "中性", skipped: "已跳过",
  stale: "已过期", success: "成功", timed_out: "超时", startup_failure: "启动失败",
};

function parseActionsInputs(raw: string): { ok: true; value: Record<string, string> } | { ok: false; message: string } {
  const trimmed = raw.trim();
  if (!trimmed) return { ok: true, value: {} };
  const result: Record<string, string> = {};
  if (trimmed.startsWith("{")) {
    let parsed: unknown;
    try {
      parsed = JSON.parse(trimmed);
    } catch {
      return { ok: false, message: "自定义 inputs 不是合法 JSON 对象" };
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ok: false, message: "自定义 inputs 必须为键值对 JSON 对象" };
    }
    for (const [key, value] of Object.entries(parsed as Record<string, unknown>)) {
      if (typeof value !== "string") {
        return { ok: false, message: `输入参数 ${key} 的值必须为字符串` };
      }
      result[key] = value;
    }
  } else {
    for (const line of trimmed.split("\n")) {
      const clean = line.trim();
      if (!clean) continue;
      const eq = clean.indexOf("=");
      if (eq <= 0) {
        return { ok: false, message: `格式无效：「${clean}」，请使用 JSON 对象或每行 KEY=VALUE` };
      }
      result[clean.slice(0, eq).trim()] = clean.slice(eq + 1);
    }
  }
  const entries = Object.entries(result);
  if (entries.length > 32) {
    return { ok: false, message: "自定义 inputs 最多支持 32 项" };
  }
  for (const [key, val] of entries) {
    if (!key || key.length > 64 || val.length > 512 || key.includes("\0") || val.includes("\0")) {
      return { ok: false, message: `输入参数 ${key || "(空键)"} 超出长度限制或含非法字符` };
    }
  }
  return { ok: true, value: result };
}

function isValidRef(value: string): boolean {
  if (!value) return true;
  return value.length <= 255 && !/[\s\\]|\.\./.test(value);
}

function PendingRetryButton({
  hub,
  pendingCmd,
  onDone,
  onError,
}: {
  hub: Hub;
  pendingCmd: PendingCommand | null;
  onDone: (outcome: CommandOutcome) => void;
  onError: (msg: string) => void;
}) {
  if (!pendingCmd || !hub.pending.some(p => p.idempotency_key === pendingCmd.idempotency_key)) return null;
  const retryLock = `retry:${pendingCmd.idempotency_key}`;
  const retrying = hub.isBusy(retryLock);
  return (
    <ActionButton
      size="sm"
      disabled={!hub.connectedLive || retrying}
      disabledReason={hub.whyCannot(undefined, retryLock)}
      onClick={() => {
        void hub.retry(pendingCmd).then(outcome => {
          if (outcome.ok) onDone(outcome);
          else if (outcome.error) onError(outcome.error);
        });
      }}
    >
      {retrying ? "正在核对…" : "核对结果"}
    </ActionButton>
  );
}

export function GitHubActionsPanel({ hub, project, jump, embedded = false }: {
  hub: Hub; project: Project; jump: { id: string; nonce: number } | null; embedded?: boolean;
}) {
  const route = `/api/projects/${encodeURIComponent(project.project_id)}/github-actions`;
  const [id, select] = useState("");

  const actionsQuery = useScopedQuery<ProjectActionsView>({
    hub,
    route,
    enabled: Boolean(hub.generation),
    resetKey: `${hub.generation ?? ""}\0${route}`,
    deps: [hub.domainRevs.actions],
  });

  const data = actionsQuery.data;
  const loading = actionsQuery.loading;
  const refreshing = actionsQuery.refreshing;

  useEffect(() => {
    if (!jump) return;
    if (jump.id) select(jump.id);
    if (data && jump.id && !data.operations.some(item => item.operation_id === jump.id)) {
      actionsQuery.reload();
    }
  }, [jump]);

  const handleSubmitted = (outcome: CommandOutcome) => {
    if (outcome.ok && outcome.receipt && outcome.receipt.result.operation_id != null) {
      select(String(outcome.receipt.result.operation_id));
    }
    actionsQuery.reload();
  };

  const selected = id ? data?.operations.find(item => item.operation_id === id) : data?.operations[0];
  return (
    <div className={embedded ? "ch-actions-embedded" : "ch-split"}>
      <section className={embedded ? "ch-actions-embedded-list" : "ch-list-pane"} aria-label="GitHub Actions 操作记录">
        <div className="ch-list-header">
          <div className="ch-list-title-row">
            <h1 className="ch-list-title">GitHub Actions</h1>
            <ActionButton size="sm" disabled={loading || refreshing} onClick={actionsQuery.reload}>
              <IconRefresh size={13} />{loading || refreshing ? "刷新中…" : "刷新概览"}
            </ActionButton>
          </div>
          <span className="ch-muted">Hub 最多显示 50 条操作，未决触发优先</span>
        </div>
        <div className="ch-list-scroll">
          {data && !data.operations.length && <EmptyState title="暂无操作记录" />}
          {data?.operations.map(item => {
            const active = item.operation_id === selected?.operation_id;
            return (
              <button type="button" key={item.operation_id} className={`ch-list-row ${active ? "selected" : ""}`}
                aria-pressed={active} onClick={() => select(item.operation_id)}>
                <div className="ch-row-top">
                  <span className="ch-row-title">{item.action === "link" ? "只读关联" : "触发工作流"} {item.run_id && `#${item.run_id}`}</span>
                  <MatchBadge result={item.result} />
                </div>
                <div className="ch-row-meta"><span className="ch-row-sub">{item.target.repository} · 工作流 {item.target.workflow_id}</span></div>
                <div className="ch-row-meta">
                  <span className="ch-mono" title={item.operation_id}>{shortenId(item.operation_id, 11, 4)}</span>
                  <span>{formatLocalTime(item.updated_at)}</span>
                </div>
              </button>
            );
          })}
        </div>
      </section>
      <section className="ch-single-pane" aria-label="GitHub Actions 项目概览">
        <h2 className="ch-detail-title">{project.name} · GitHub Actions</h2>
        {actionsQuery.refreshError && (
          <ErrorNotice
            tone="warn"
            code={actionsQuery.refreshError}
            prefix="后台刷新概览失败（已保留上次结果）"
            action={(
              <button type="button" className="ch-btn ch-btn-sm" onClick={actionsQuery.reload}>
                重试
              </button>
            )}
          />
        )}
        {actionsQuery.error ? <ErrorNotice code={actionsQuery.error} prefix="读取概览失败" /> : !data ? <EmptyState title="正在查询项目概览…" />
          : <>
            {data.target
              ? <ActionsForm
                  key={JSON.stringify(data.target)}
                  hub={hub}
                  projectId={project.project_id}
                  route={route}
                  onSubmitted={handleSubmitted}
                  target={data.target}
                  canDispatch={data.can_dispatch}
                />
              : <ErrorNotice tone="warn" code={`actions_${data.reason}`} />}
            {selected ? (
              <OperationDetail
                hub={hub}
                projectId={project.project_id}
                route={route}
                onSubmitted={handleSubmitted}
                item={selected}
                target={data.target}
              />
            ) : id && (loading || refreshing
              ? <EmptyState title="正在刷新操作记录…" />
              : <Callout tone="warn">当前概览中未找到操作 <IdChip value={id} />，请核对项目或刷新概览。</Callout>)}
          </>}
      </section>
    </div>
  );
}

function TargetDetails({ target }: { target: ActionsTarget }) {
  const inputEntries = Object.entries(target.inputs ?? {});
  return (
    <div className="ch-section" style={{ overflowWrap: "anywhere", gap: 6 }}>
      <div>仓库 <strong>{target.repository}</strong>　工作流 ID <strong>{target.workflow_id}</strong></div>
      <div>提交 SHA <span className="ch-mono">{target.commit}</span></div>
      {target.api_base_url && (
        <div>API 地址 <span className="ch-mono">{target.api_base_url}</span></div>
      )}
      {target.ref && (
        <div>目标引用（ref） <span className="ch-mono">{target.ref}</span></div>
      )}
      {inputEntries.length > 0 && (
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
          <span>输入参数</span>
          {inputEntries.map(([k, v]) => (
            <span key={k} className="ch-code-tag ch-mono">{k}={v}</span>
          ))}
        </div>
      )}
    </div>
  );
}

function ActionsForm({ hub, projectId, route, target, canDispatch, onSubmitted }: {
  hub: Hub;
  projectId: string;
  route: string;
  target: ActionsTarget;
  canDispatch: boolean;
  onSubmitted: (outcome: CommandOutcome) => void;
}) {
  const [runId, setRunId] = useState("");
  const [customRef, setCustomRef] = useState(target.ref ?? "");
  const [inputsText, setInputsText] = useState(() =>
    target.inputs && Object.keys(target.inputs).length > 0 ? JSON.stringify(target.inputs, null, 2) : "",
  );
  const [confirm, setConfirm] = useState(false);

  const linkAction = useCommandAction(hub);
  const dispatchAction = useCommandAction(hub);

  const valid = /^[1-9][0-9]*$/.test(runId) && Number.isSafeInteger(Number(runId));
  const trimmedRef = customRef.trim();
  const refValid = isValidRef(trimmedRef);
  const parsedInputs = useMemo(() => parseActionsInputs(inputsText), [inputsText]);

  const effectiveTarget: ActionsTarget = {
    ...target,
    ref: trimmedRef || null,
    inputs: parsedInputs.ok ? parsedInputs.value : (target.inputs ?? {}),
  };

  const link = route + "/link";
  const dispatch = route + "/dispatch";
  const linkLockKey = `actions:${projectId}:link`;
  const dispatchLockKey = `actions:${projectId}:dispatch`;
  const linking = linkAction.isRunning("link");
  const dispatching = dispatchAction.isRunning("dispatch");

  const linkBlocked = hub.whyCannot("resource.read", linkLockKey)
    ?? (hub.pending.some(p => p.route === link) ? "请先核对上次关联请求" : !valid ? "请输入有效的正整数运行编号" : undefined);
  const dispatchBlocked = hub.whyCannot("actions.dispatch", dispatchLockKey)
    ?? (hub.pending.some(p => p.route === dispatch) ? "请先核对上次触发请求"
      : !canDispatch ? "Hub 当前不允许触发"
        : !refValid ? "自定义 ref 格式无效（不能含空白、反斜杠或 ..）"
          : !parsedInputs.ok ? parsedInputs.message : undefined);

  const handleLinkSubmit = async () => {
    if (linkBlocked || linking) return;
    const outcome = await linkAction.run(link, { run_id: Number(runId) }, "POST", {
      actionKey: "link",
      lockKey: linkLockKey,
    });
    if (outcome.ok) setRunId("");
    onSubmitted(outcome);
  };

  const handleConfirmDispatch = async () => {
    if (dispatching || dispatchBlocked) return;
    const outcome = await dispatchAction.run(dispatch, effectiveTarget as unknown as Json, "POST", {
      actionKey: "dispatch",
      lockKey: dispatchLockKey,
    });
    onSubmitted(outcome);
    if (outcome.ok) {
      setConfirm(false);
    }
  };

  return (
    <section className="ch-card">
      <div className="ch-section-head">
        <h3 className="ch-section-title">已批准的目标</h3>
        <ActionButton
          disabled={!!dispatchBlocked || dispatching}
          disabledReason={dispatchBlocked}
          onClick={() => { dispatchAction.clearError(); setConfirm(true); }}
        >
          <IconPlay size={12} />{dispatching ? "触发中…" : "触发工作流"}
        </ActionButton>
      </div>
      <TargetDetails target={target} />
      {canDispatch && (
        <div className="ch-card-subtle ch-form-stack">
          <label className="ch-field">
            <span className="ch-field-label">自定义触发引用 ref（选填，分支名或标签）</span>
            <input
              className="ch-input ch-input-sm ch-input-mono"
              value={customRef}
              maxLength={255}
              placeholder={target.ref || "留空使用默认配置或提交对应引用"}
              onChange={e => setCustomRef(e.target.value)}
            />
            {!refValid && <span className="ch-field-hint" role="alert">ref 不能包含空白、反斜杠或 ..，且不超过 255 字符。</span>}
          </label>
          <label className="ch-field">
            <span className="ch-field-label">自定义工作流输入 inputs（选填，JSON 对象或每行 KEY=VALUE）</span>
            <textarea
              className="ch-textarea ch-input-mono"
              rows={3}
              spellCheck={false}
              value={inputsText}
              placeholder={'{\n  "environment": "staging"\n}'}
              onChange={e => setInputsText(e.target.value)}
            />
            {!parsedInputs.ok && <span className="ch-field-hint" role="alert">{parsedInputs.message}</span>}
          </label>
        </div>
      )}
      {!canDispatch && <p className="ch-field-hint">
        {hub.snapshot?.available_actions.includes("actions.dispatch")
          ? "Hub 尚未启用触发，或该工作流仍有未决触发。请先核对原操作。"
          : "当前账号没有触发权限，可以关联已有运行。"}
      </p>}
      <form className="ch-btn-group" onSubmit={e => {
        e.preventDefault();
        void handleLinkSubmit();
      }}>
        <label htmlFor="actions-run-id">GitHub run ID</label>
        <input className="ch-input ch-input-mono" id="actions-run-id" style={{ width: 185 }} inputMode="numeric"
          placeholder="填写已有运行的数字 ID" value={runId} onChange={e => setRunId(e.target.value.trim())} />
        <ActionButton type="submit" variant="primary" disabled={!!linkBlocked || linking} disabledReason={linkBlocked}>
          {linking ? "关联中…" : "只读关联"}
        </ActionButton>
      </form>
      {runId && !valid && <span role="alert">请输入有效的正整数运行编号</span>}
      {linkAction.error && (
        <ErrorNotice
          code={linkAction.error}
          prefix="只读关联失败"
          action={
            <PendingRetryButton
              hub={hub}
              pendingCmd={linkAction.pendingConflict}
              onDone={outcome => { linkAction.clearError(); onSubmitted(outcome); }}
              onError={linkAction.setError}
            />
          }
        />
      )}
      <ConfirmDialog
        open={confirm}
        title="核对目标并触发 GitHub Actions"
        confirmLabel="确认触发"
        busy={dispatching}
        confirmDisabled={!dispatching && Boolean(dispatchBlocked)}
        confirmDisabledReason={dispatchBlocked}
        description={(
          <div className="ch-form-stack">
            <TargetDetails target={effectiveTarget} />
            <p style={{ margin: 0 }}>确认触发该 GitHub Actions 工作流？</p>
            {dispatchAction.error && (
              <ErrorNotice
                code={dispatchAction.error}
                prefix="触发工作流失败"
                action={
                  <PendingRetryButton
                    hub={hub}
                    pendingCmd={dispatchAction.pendingConflict}
                    onDone={outcome => {
                      dispatchAction.clearError();
                      setConfirm(false);
                      onSubmitted(outcome);
                    }}
                    onError={dispatchAction.setError}
                  />
                }
              />
            )}
          </div>
        )}
        onCancel={() => {
          if (!dispatching) {
            dispatchAction.clearError();
            setConfirm(false);
          }
        }}
        onConfirm={() => { void handleConfirmDispatch(); }}
      />
    </section>
  );
}

function MatchBadge({ result }: { result: ActionsOperation["result"] }) {
  if (!result) return <StatusBadge value="pending" label="等待核对" />;
  return <StatusBadge value={result.state === "matched" ? "active" : result.state === "rejected" ? "failed" : "needs_review"}
    label={states[result.state]} />;
}

function OperationDetail({ hub, projectId, route, item, target, onSubmitted }: {
  hub: Hub;
  projectId: string;
  route: string;
  item: ActionsOperation;
  target: ActionsTarget | null;
  onSubmitted: (outcome: CommandOutcome) => void;
}) {
  const { result, operation_id, correlation_id } = item;
  const refreshAction = useCommandAction(hub);
  const original = target?.repository === item.target.repository && target.workflow_id === item.target.workflow_id
    && target.commit === item.target.commit;
  const refresh = `${route}/${encodeURIComponent(operation_id)}/refresh`;
  const refreshLockKey = `actions:${projectId}:refresh:${operation_id}`;
  const refreshingOp = refreshAction.isRunning("refresh");
  const blocked = hub.whyCannot("resource.read", refreshLockKey) ?? (!original ? "需恢复原操作的目标配置"
    : hub.pending.some(p => p.route === refresh) ? "请先核对上次刷新请求" : undefined);
  const titlePrefix = item.target.title_prefix ?? "";
  const correlationDisplay = correlation_id ? `${titlePrefix}${correlation_id}` : null;

  useEffect(() => {
    refreshAction.clearError();
  }, [operation_id]);

  const handleRefresh = async () => {
    if (blocked || refreshingOp) return;
    const outcome = await refreshAction.run(refresh, {}, "POST", {
      actionKey: "refresh",
      lockKey: refreshLockKey,
    });
    onSubmitted(outcome);
  };

  return (
    <section className="ch-card">
      <div className="ch-section-head">
        <h3 className="ch-section-title">{item.action === "link" ? "只读关联记录" : "工作流触发记录"}</h3>
        {result?.state !== "rejected" && (
          <ActionButton disabled={!!blocked || refreshingOp} disabledReason={blocked} onClick={() => { void handleRefresh(); }}>
            <IconRefresh size={13} />{refreshingOp ? "刷新中…" : "刷新原操作"}
          </ActionButton>
        )}
      </div>
      {refreshAction.error && (
        <ErrorNotice
          code={refreshAction.error}
          prefix="刷新原操作失败"
          action={
            <PendingRetryButton
              hub={hub}
              pendingCmd={refreshAction.pendingConflict}
              onDone={outcome => { refreshAction.clearError(); onSubmitted(outcome); }}
              onError={refreshAction.setError}
            />
          }
        />
      )}
      {!original && <Callout tone="warn" title="当前配置与原目标不一致，暂时无法刷新"><TargetDetails target={item.target} /></Callout>}
      <TargetDetails target={item.target} />
      <KeyValueGrid items={[
        { label: "关联结果", value: <MatchBadge result={result} /> },
        { label: "GitHub run ID", value: item.run_id ? <IdChip full value={String(item.run_id)} /> : "尚未查到" },
        { label: "运行进度", value: result?.status ? progress[result.status] : "暂无数据" },
        { label: "运行结论", value: result?.conclusion ? conclusions[result.conclusion] : "暂无结论" },
      ]} />
      {!result ? <Callout tone="info">Hub 已登记操作，尚未取得结果。请刷新原操作。</Callout>
        : result.state !== "matched" && <Callout tone={result.state === "rejected" ? "danger" : "warn"} title={states[result.state]}>
          {reasons[result.reason] ?? result.reason}
          {result.state === "manual_review" && <div>请在 GitHub 按运行名称、提交和 run ID 人工核对，再刷新原操作。请勿重复触发。</div>}
        </Callout>}
      <div>操作编号 <IdChip value={operation_id} full /></div>
      {correlationDisplay && (
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          <span>关联标识</span>
          <span className="ch-mono">{correlationDisplay}</span>
          {item.target.correlation_input && (
            <span className="ch-code-tag">输入字段 {item.target.correlation_input}</span>
          )}
        </div>
      )}
      <KeyValueGrid items={[
        { label: "登记时间", value: <TimeText value={item.created_at} /> },
        { label: "最近更新", value: <TimeText value={item.updated_at} /> },
        { label: "GitHub API 版本", value: item.api_version },
        { label: "同一工作流并发上限", value: item.dispatch_limit },
        { label: "触发等待上限", value: formatDuration(item.dispatch_timeout_seconds) },
        { label: "恢复查询上限", value: formatDuration(item.lookup_timeout_seconds) },
      ]} />
    </section>
  );
}
