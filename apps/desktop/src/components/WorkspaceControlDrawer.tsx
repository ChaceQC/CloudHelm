import { useEffect, useState } from "react";
import type { AgentSummary } from "../hub-contract.generated";
import { codeOf, sessionChanged } from "../api";
import { buildOperationJump, type AppNavigation } from "../lib/navigation";
import { useCommandAction } from "../lib/useCommandAction";
import type {
  DevelopmentEnvironmentListView,
  DevelopmentEnvironmentView,
  PendingCommand,
  Task,
  WorkspaceHandoffRecord,
  WorkspaceView,
} from "../types";
import type { CommandOutcome, Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { HandoffDiff } from "./HandoffDiff";
import { HumanWorkspaceEditor, type WorkspaceEditorView } from "./HumanWorkspaceEditor";
import { IconFolder, IconPlay, IconRefresh, IconTerminal } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge } from "./Primitives";

type DrawerProps = {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  version: {
    expected_version: number;
    expected_control_revision: number;
    expected_input_validity_revision: number;
  };
  item: AgentSummary["work_items"][number];
  onRefresh: () => void;
};

const changeLabels = { added: "新增", modified: "修改", deleted: "删除" };
const profileLabels: Record<string, string> = {
  "compose-dev-r1": "多服务 Compose",
  "container-dev-r1": "单开发容器",
};

const isConcretePath = (value: string) => Boolean(value.trim()) && !/[*?[\]{]/.test(value);

const devEnvCalloutMeta: Record<
  Exclude<DevelopmentEnvironmentView["state"], "disposed">,
  { tone: "info" | "warn" | "danger"; title: string; body: string }
> = {
  preparing: {
    tone: "info",
    title: "开发环境准备中",
    body: "正在拉起托管开发环境，请等待准备完成。",
  },
  ready: {
    tone: "info",
    title: "开发环境运行中",
    body: "不需要调试时，可点击上方「销毁」按钮释放主机资源。",
  },
  suspended: {
    tone: "warn",
    title: "开发环境已暂停",
    body: "当前环境已暂停并保留工作区数据；需要继续时可点击「恢复」，不再使用时可点击「销毁」释放资源。",
  },
  failed: {
    tone: "danger",
    title: "开发环境异常",
    body: "最近一次启动或操作失败，请查看下方原因，或点击「重置数据」「销毁」后重新准备。",
  },
};

export function WorkspaceControlDrawer({ hub, task, nav, version, item, onRefresh }: DrawerProps) {
  const workspaceId = item.workspace_id;
  const route = `/api/workspaces/${encodeURIComponent(workspaceId ?? "")}`;
  const devEnvListRoute = `/api/projects/${encodeURIComponent(task.project_id)}/tasks/${encodeURIComponent(task.task_id)}/development-environments`;
  const work = task.work_items.find(entry => entry.work_item_id === item.work_item_id);
  const actions = hub.availableActions;
  const canQuery = !!workspaceId && !!hub.generation && !!actions?.includes("operation.query")
    && actions.includes("resource.read");
  const readEditor = !!actions?.includes("workspace.write");
  const [workspace, setWorkspace] = useState<WorkspaceView | null>(null);
  const [editor, setEditor] = useState<WorkspaceEditorView | null>(null);
  const [loading, setLoading] = useState(true);
  const [wsError, setWsError] = useState("");
  const [reload, setReload] = useState(0);
  const [handoffId, setHandoffId] = useState(item.handoff_id);
  const [handoffReason, setHandoffReason] = useState("");
  const [handoff, setHandoff] = useState<WorkspaceHandoffRecord | null>(null);
  const [envList, setEnvList] = useState<DevelopmentEnvironmentView[]>([]);
  const [envId, setEnvId] = useState("");
  const [devEnv, setDevEnv] = useState<DevelopmentEnvironmentView | null>(null);
  const [resetDataRev, setResetDataRev] = useState("");
  const [previewEnabled, setPreviewEnabled] = useState(false);
  const [lastPrepareOpId, setLastPrepareOpId] = useState("");
  const [envError, setEnvError] = useState("");
  const [confirmDisposeEnv, setConfirmDisposeEnv] = useState(false);
  const cursor = hub.events.find(event => event.aggregate_kind === "workspace" && event.aggregate_id === workspaceId)?.cursor;

  const handoffAction = useCommandAction(hub);
  const devEnvAction = useCommandAction(hub);

  const takingOver = handoffAction.isRunning("takeover");
  const confirmingInput = handoffAction.isRunning("confirm-input");
  const preparingEnv = devEnvAction.isRunning("prepare");
  const suspendingEnv = devEnvAction.isRunning("suspend");
  const resumingEnv = devEnvAction.isRunning("resume");
  const resettingData = devEnvAction.isRunning("reset_data");
  const disposingEnv = devEnvAction.isRunning("dispose");

  const activePending = (pendingCmd: PendingCommand | null) =>
    pendingCmd && hub.pending.some(p => p.idempotency_key === pendingCmd.idempotency_key) ? pendingCmd : null;
  const handoffPending = activePending(handoffAction.pendingConflict);
  const devEnvPending = activePending(devEnvAction.pendingConflict);

  const refresh = () => {
    setReload(count => count + 1);
    onRefresh();
  };

  useEffect(() => { setHandoffId(item.handoff_id); }, [item.handoff_id]);
  useEffect(() => {
    if (!canQuery) return;
    let current = true;
    const load = async () => {
      const [value, record] = await Promise.all([
        hub.query<WorkspaceView>(route, () => current),
        handoffId ? hub.query<WorkspaceHandoffRecord>(
          `${route}/handoffs/${encodeURIComponent(handoffId)}`, () => current,
        ) : null,
      ]);
      if (!current) return;
      setWorkspace(value);
      setHandoff(record);
      if (!readEditor || !value.workspace.files || value.pending_operation_ids.length
          || (record?.state === "human_owned" && record.human_user_id !== hub.identity?.user_id)
          || record?.state === "handoff_pending" || record?.state === "return_pending"
          || (record?.state === "agent_owned" && (task.input_status !== "valid"
            || task.input_validity_revision !== value.input_validity_revision))) {
        setEditor(null);
        return;
      }
      const view = await hub.postRead<WorkspaceEditorView>(`${route}/editor`, {});
      if (current) setEditor(view);
    };
    setLoading(true);
    setWsError("");
    void load().catch(reason => {
      if (current && !sessionChanged(reason)) setWsError(codeOf(reason));
    }).finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [canQuery, readEditor, route, handoffId, item.handoff_state, cursor, reload,
    hub.generation, task.control_revision, task.input_validity_revision, task.input_status]);

  const pending = [...new Set([...(workspace?.pending_operation_ids ?? []), ...(devEnv?.pending_operation_ids ?? [])])];
  const owner = !!handoff && handoff.human_user_id === hub.identity?.user_id;
  const agentOwned = !handoff || handoff.state === "agent_owned";
  const blocked = hub.whyCannot("workspace.write") ?? (
    loading || !workspace || handoffId !== (handoff?.handoff_id ?? null) ? "正在核对工作区和交接状态"
      : wsError ? "请刷新工作区后再操作"
      : pending.length || hub.pending.some(command => command.route.startsWith(`${route}/`)) ? "请先核对未结束的操作"
      : workspace.task_version > version.expected_version ? "任务版本已变化，请刷新"
      : undefined);
  const guardFields = editor && !blocked ? {
    ...version,
    input_set_ref: editor.input_set_ref,
    expected_workspace_revision: editor.binding.workspace_revision,
    expected_write_generation: editor.binding.write_generation,
  } : null;
  const devTaskGuard = !blocked ? {
    expected_version: version.expected_version,
    expected_control_revision: version.expected_control_revision,
  } : null;
  const taskBlocked = !["active", "draft"].includes(task.state) || task.cancellation || task.ordinary_progress_closed
    ? "当前任务暂时无法继续开发" : undefined;
  const confirmTaskBlocked = !["active", "draft", "paused"].includes(task.state)
    || task.cancellation || task.ordinary_progress_closed
    ? "当前任务暂时无法确认输入" : undefined;
  const progressBlocked = taskBlocked ?? (task.input_status !== "valid" ? "请先核对任务输入"
    : !work || !["ready", "running", "submitted"].includes(work.state) ? "当前工作项不可编辑" : undefined);
  const writeDisabled = blocked ?? (guardFields ? undefined : "请等待工作区文件就绪");
  const takeoverDisabled = progressBlocked ?? writeDisabled;
  const confirmDisabled = blocked ?? hub.whyCannot("task.command") ?? confirmTaskBlocked
    ?? (!owner ? "请由交还工作区的用户确认" : undefined);

  const requestHandoff = async (action: "takeover" | "return") => {
    if (!guardFields || !editor || handoffAction.isRunning(action)) return;
    const outcome = await handoffAction.run(
      `${route}/handoffs`,
      {
        ...guardFields, action, expected_manifest_digest: editor.manifest_digest,
        reason: action === "takeover" ? handoffReason.trim() || "接手修改工作区文件" : "交还工作区给 Agent",
        ...(action === "return" ? { handoff_id: handoffId } : {}),
      },
      "POST",
      { actionKey: action, lockKey: `workspace:${workspaceId ?? ""}:handoff` },
    );
    if (outcome.ok) {
      const record = outcome.receipt?.result.handoff as WorkspaceHandoffRecord;
      setHandoffId(record.handoff_id);
      setHandoff(record);
      setHandoffReason("");
      refresh();
    }
  };

  const confirmHandoffInput = async () => {
    if (confirmDisabled || !handoff?.returned?.snapshot || confirmingInput) return;
    const outcome = await handoffAction.run(
      `${route}/handoffs/${encodeURIComponent(handoff.handoff_id)}/confirm-input`,
      { ...version, returned_snapshot: handoff.returned.snapshot },
      "POST",
      { actionKey: "confirm-input", lockKey: `workspace:${workspaceId ?? ""}:confirm-input` },
    );
    if (outcome.ok) refresh();
  };

  const envCursor = hub.events.find(event => event.aggregate_kind === "workspace_development_environment")?.cursor;
  const openDevOperation = (operationId: string) => nav.openOperation(
    buildOperationJump(operationId, {
      taskId: task.task_id,
      workspaceId: workspaceId ?? undefined,
      environmentId: devEnv?.environment_id ?? (envId.trim() || undefined),
      fallback: "development",
    }),
  );
  const loadDevEnv = (target = envId.trim()) => {
    if (!canQuery || !target) return;
    setEnvError("");
    void hub.query<DevelopmentEnvironmentView>(`/api/development-environments/${encodeURIComponent(target)}`).then(
      value => {
        if (value.workspace_id === workspaceId) {
          setDevEnv(value);
          setEnvId(value.environment_id);
        } else {
          setEnvError("该环境不属于当前工作区");
        }
      },
      reason => { if (!sessionChanged(reason)) setEnvError(codeOf(reason)); },
    );
  };

  useEffect(() => {
    if (!canQuery || !workspaceId) return;
    let active = true;
    void hub.query<DevelopmentEnvironmentListView>(devEnvListRoute, () => active).then(
      response => {
        if (!active) return;
        const matched = (response.items ?? []).filter(entry => entry.workspace_id === workspaceId);
        setEnvList(matched);
        const preferred = matched.find(entry => entry.environment_id === envId)
          ?? matched.find(entry => entry.state !== "disposed")
          ?? matched[0]
          ?? null;
        if (preferred) {
          setEnvId(preferred.environment_id);
          setDevEnv(preferred);
        } else {
          setEnvId("");
          setDevEnv(null);
        }
      },
      reason => { if (active && !sessionChanged(reason)) setEnvError(codeOf(reason)); },
    );
    return () => { active = false; };
  }, [canQuery, workspaceId, devEnvListRoute, envCursor, reload, hub.generation]);

  const prepareDevEnv = async () => {
    if (!devTaskGuard || preparingEnv) return;
    setEnvError("");
    const body = previewEnabled
      ? { ...devTaskGuard, action: "prepare", preview: true }
      : { ...devTaskGuard, action: "prepare" };
    const outcome = await devEnvAction.run(
      `${route}/development-environments`,
      body,
      "POST",
      { actionKey: "prepare", lockKey: `workspace:${workspaceId ?? ""}:dev-env:prepare` },
    );
    if (outcome.ok) {
      const createdId = outcome.receipt?.result.environment_id;
      const prepareOpId = outcome.receipt?.result.operation_id;
      if (typeof prepareOpId === "string" && previewEnabled) {
        setLastPrepareOpId(prepareOpId);
      }
      if (typeof createdId === "string") {
        setEnvId(createdId);
        loadDevEnv(createdId);
      }
      refresh();
    }
  };

  const controlDevEnv = async (action: "suspend" | "resume" | "reset_data" | "dispose"): Promise<CommandOutcome> => {
    if (!devTaskGuard || !devEnv) return { ok: false };
    setEnvError("");
    const obs = devEnv.latest_observation;
    const dataRev = obs?.data_revision ?? devEnv.data_revision ?? null;
    const body: Record<string, unknown> = {
      ...devTaskGuard,
      action,
      expected_environment_revision: devEnv.environment_revision,
    };
    if (action === "reset_data") {
      const targetRev = resetDataRev.trim() || dataRev || "dev-data-r1";
      body.target_data_revision = targetRev;
    }
    const routeSuffix = action === "reset_data" ? "reset-data" : action;
    const outcome = await devEnvAction.run(
      `/api/development-environments/${encodeURIComponent(devEnv.environment_id)}/${routeSuffix}`,
      body,
      "POST",
      { actionKey: action, lockKey: `dev-env:${devEnv.environment_id}:${action}` },
    );
    if (outcome.ok) {
      loadDevEnv(devEnv.environment_id);
      refresh();
    }
    return outcome;
  };

  const handleConfirmDisposeEnv = async () => {
    if (!devEnv || disposingEnv) return;
    const outcome = await controlDevEnv("dispose");
    if (outcome.ok) {
      setConfirmDisposeEnv(false);
    }
  };

  if (!workspaceId) return <Callout>该工作项还没有工作区。</Callout>;
  if (!canQuery) return <Callout tone="warn">查看工作区需要读取资源和查询操作的权限。</Callout>;
  const environmentDisabled = takeoverDisabled ?? (!agentOwned ? "请等待工作区交还" : undefined);
  const knownPaths = [
    ...new Set([
      ...(handoff?.changes.map(change => change.path) ?? []),
      ...(item.capabilities.build_candidate_mutable_paths.filter(isConcretePath) ?? []),
    ]),
  ];
  const devEnvState = devEnv?.state;
  const suspendDisabledReason = !devEnv
    ? "请先选择或准备开发环境"
    : disposingEnv
      ? "正在销毁开发环境"
      : devEnvState === "disposed"
        ? "开发环境已销毁"
        : devEnvState === "suspended"
          ? "开发环境已处于暂停状态"
          : devEnvState === "preparing"
            ? "开发环境正在准备中，暂不能暂停"
            : devEnvState === "failed"
              ? "开发环境异常，无法暂停"
              : !devTaskGuard
                ? blocked
                : undefined;
  const resumeDisabledReason = !devEnv
    ? "请先选择或准备开发环境"
    : disposingEnv
      ? "正在销毁开发环境"
      : devEnvState === "disposed"
        ? "开发环境已销毁"
        : devEnvState === "ready"
          ? "开发环境已在运行中"
          : devEnvState === "preparing"
            ? "开发环境正在准备中"
            : devEnvState === "failed"
              ? "开发环境异常，请重置数据或重新准备"
              : environmentDisabled;
  const resetDataDisabledReason = !devEnv
    ? "请先选择或准备开发环境"
    : disposingEnv
      ? "正在销毁开发环境"
      : devEnvState === "disposed"
        ? "开发环境已销毁"
        : devEnvState === "preparing"
          ? "开发环境正在准备中，暂不能重置数据"
          : environmentDisabled;
  const disposeDisabledReason = !devEnv
    ? "请先选择或准备开发环境"
    : disposingEnv
      ? "正在销毁开发环境"
      : devEnvState === "disposed"
        ? "开发环境已销毁"
        : !devTaskGuard
          ? blocked
          : undefined;
  const devEnvCallout = devEnv && devEnv.state !== "disposed" ? devEnvCalloutMeta[devEnv.state] : null;
  return (
    <div className="ch-form-stack">
      <div className="ch-card">
        <div className="ch-section-head">
          <h3 className="ch-section-title"><IconFolder size={14} />工作区交接</h3>
          <div className="ch-btn-group">
            {handoff && (
              <StatusBadge
                value={handoff.state}
                label={handoff.state === "agent_owned" && handoff.returned?.snapshot ? "已交还" : undefined}
              />
            )}
            <ActionButton size="sm" disabled={loading} onClick={() => { void hub.refresh(); refresh(); }}>
              <IconRefresh size={12} />{loading ? "正在核对…" : "刷新工作区"}
            </ActionButton>
          </div>
        </div>
        {workspace && (
          <div className="ch-btn-group">
            <IdChip value={workspaceId} label="工作区" />
            <span>工作区版本 {workspace.workspace.binding.workspace_revision} · 写入版本 {workspace.workspace.binding.write_generation}</span>
            <IdChip value={workspace.workspace.binding.base_commit} label="起始提交" />
            {handoff && <span className="ch-muted">接管人 {owner ? "我" : handoff.human_user_id}</span>}
          </div>
        )}
        {wsError && <ErrorNotice code={wsError} prefix="工作区查询失败" />}
        {workspace && !workspace.workspace.files && <Callout>正在等待工作区文件就绪。</Callout>}
        {pending.length > 0 && (
          <Callout tone="warn">
            <div className="ch-btn-group">
              <span>以下操作还未结束，请等待执行器确认。</span>
              {pending.map(id => (
                <IdChip
                  key={id}
                  value={id}
                  onClick={() => nav.openOperation(
                    buildOperationJump(id, {
                      taskId: task.task_id,
                      workspaceId,
                      environmentId: devEnv?.environment_id,
                    }),
                  )}
                />
              ))}
            </div>
          </Callout>
        )}
        {handoff?.state === "handoff_pending" && <Callout>已申请接手。等执行器确认 Agent 停止写入后才能编辑。</Callout>}
        {handoff?.state === "return_pending" && <Callout>已申请交还，正在保存交还快照。此时不能再改文件。</Callout>}
        {workspace && handoff?.state === "human_owned" && (owner ? (
          <HumanWorkspaceEditor
            key={handoff.handoff_id}
            hub={hub}
            route={route}
            editor={editor}
            version={version}
            workspace={workspace}
            taskId={task.task_id}
            workItemId={item.work_item_id}
            writableGlobs={item.capabilities.build_candidate_mutable_paths}
            knownPaths={knownPaths}
            writeDisabled={writeDisabled ?? progressBlocked}
            returnDisabled={writeDisabled}
            onRefresh={refresh}
            onReturn={() => void requestHandoff("return")}
          />
        ) : <Callout>只有接管人可以修改文件和交还工作区。</Callout>)}

        {handoff?.state === "agent_owned" && handoff.returned?.snapshot && (
          <div className="ch-form-stack">
            {handoff.changes.length > 0 && <div className="ch-btn-group">
              <strong>本次交还改动了 {handoff.changes.length} 个文件</strong>
              {handoff.changes.map(change => (
                <span key={change.path} className="ch-code-inline">{changeLabels[change.kind]} {change.path}</span>
              ))}
            </div>}
            <HandoffDiff hub={hub} handoff={handoff} />
            {workspace && workspace.task_version > version.expected_version ? (
              <span role="status">正在同步交还后的任务输入…</span>
            ) : task.input_status === "needs_review" ? (
              <Callout tone="warn" action={(
                <ActionButton
                  size="sm"
                  variant="primary"
                  disabled={!!confirmDisabled || confirmingInput}
                  disabledReason={confirmDisabled}
                  onClick={() => void confirmHandoffInput()}
                >
                  {confirmingInput ? "确认中…" : "确认交还输入"}
                </ActionButton>
              )}>
                {owner ? "请核对接手前后的改动。确认后可从原会话继续开发，受影响的候选和验收需重新提交。"
                  : "请由交还工作区的用户核对改动并确认输入。"}
              </Callout>
            ) : task.input_status === "valid" && <Callout>当前开发输入有效。需要继续开发时，可回到原会话启动下一轮。</Callout>}
          </div>
        )}

        {workspace && agentOwned && task.input_status === "valid" && !task.ordinary_progress_closed && (
          <>
            <Callout tone="info">
              日常浏览、下载或在 Agent 空闲时快捷编辑、上传文件（文本支持 1 MiB），可直接切到任务顶部的「文件」视图操作；若需要锁定写入权并走正式交接核对，可在此申请人工接管。
            </Callout>
            <label className="ch-field">
              <span className="ch-field-label">接手说明（选填）</span>
              <input className="ch-input" maxLength={1024} value={handoffReason} disabled={!!takeoverDisabled}
                placeholder="例如，修改搜索框提示文案" onChange={event => setHandoffReason(event.target.value)} />
            </label>
            <div className="ch-btn-group">
              <ActionButton
                variant="primary"
                size="sm"
                disabled={!!takeoverDisabled || takingOver}
                disabledReason={takeoverDisabled}
                onClick={() => void requestHandoff("takeover")}
              >
                {takingOver ? "申请中…" : "申请接手此工作区"}
              </ActionButton>
              {takeoverDisabled && <span className="ch-muted">{takeoverDisabled}</span>}
            </div>
          </>
        )}
        {handoffAction.error && (
          <ErrorNotice
            code={handoffAction.error}
            prefix="交接操作失败"
            action={handoffPending ? (
              <ActionButton
                size="sm"
                disabled={!hub.connectedLive || hub.isBusy(`retry:${handoffPending.idempotency_key}`)}
                disabledReason={hub.whyCannot(undefined, `retry:${handoffPending.idempotency_key}`)}
                onClick={() => {
                  void hub.retry(handoffPending).then(res => {
                    if (res.ok) { handoffAction.clearError(); refresh(); }
                    else if (res.error) handoffAction.setError(res.error);
                  });
                }}
              >
                {hub.isBusy(`retry:${handoffPending.idempotency_key}`) ? "正在核对…" : "核对结果"}
              </ActionButton>
            ) : undefined}
          />
        )}
      </div>

      <div className="ch-card">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <IconTerminal size={14} />
            <strong style={{ fontSize: 13 }}>托管开发环境</strong>
          </div>
          {devEnv && <StatusBadge value={devEnv.state} />}
        </div>

        {envList.length > 1 && (
          <label className="ch-field">
            <span className="ch-field-label">已有开发环境</span>
            <select
              className="ch-input ch-input-mono"
              value={envId}
              onChange={e => {
                const nextId = e.target.value;
                setEnvId(nextId);
                const found = envList.find(entry => entry.environment_id === nextId) ?? null;
                setDevEnv(found);
              }}
            >
              {envList.map(entry => (
                <option key={entry.environment_id} value={entry.environment_id}>
                  {entry.environment_id} ({entry.state} · r{entry.environment_revision})
                </option>
              ))}
            </select>
          </label>
        )}

        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">开发环境 ID</span>
            <div style={{ display: "flex", gap: 6 }}>
              <input className="ch-input ch-input-mono" value={envId} onChange={e => { setEnvId(e.target.value); setDevEnv(null); }} placeholder="自动加载或输入 dev-env-..." />
              <ActionButton size="sm" disabled={!canQuery || !envId.trim()} onClick={() => loadDevEnv()}>
                <span>查询</span>
              </ActionButton>
            </div>
          </label>
          <label className="ch-field">
            <span className="ch-field-label">重置数据版本（选填）</span>
            <input className="ch-input ch-input-mono" value={resetDataRev} onChange={e => setResetDataRev(e.target.value)} placeholder="例如 dev-data-r1" />
          </label>
        </div>

        <label className="ch-check">
          <input
            type="checkbox"
            disabled={!!environmentDisabled}
            checked={previewEnabled}
            onChange={e => setPreviewEnabled(e.target.checked)}
          />
          <span>同时开启预览支持（就绪后可在「人工测试 → 预览环境」绑定开发预览）</span>
        </label>

        <div className="ch-btn-group">
          <ActionButton
            size="sm"
            variant="primary"
            disabled={!!environmentDisabled || preparingEnv || disposingEnv}
            disabledReason={environmentDisabled}
            onClick={() => void prepareDevEnv()}
          >
            <IconPlay size={11} />
            <span>{preparingEnv ? "准备中…" : "准备开发环境"}</span>
          </ActionButton>
          <ActionButton
            size="sm"
            disabled={!!suspendDisabledReason || suspendingEnv}
            disabledReason={suspendDisabledReason}
            onClick={() => void controlDevEnv("suspend")}
          >
            <span>{suspendingEnv ? "暂停中…" : "暂停"}</span>
          </ActionButton>
          <ActionButton
            size="sm"
            disabled={!!resumeDisabledReason || resumingEnv}
            disabledReason={resumeDisabledReason}
            onClick={() => void controlDevEnv("resume")}
          >
            <span>{resumingEnv ? "恢复中…" : "恢复"}</span>
          </ActionButton>
          <ActionButton
            size="sm"
            disabled={!!resetDataDisabledReason || resettingData}
            disabledReason={resetDataDisabledReason}
            onClick={() => void controlDevEnv("reset_data")}
          >
            <span>{resettingData ? "重置中…" : "重置数据"}</span>
          </ActionButton>
          <ActionButton
            size="sm"
            variant="danger"
            disabled={!!disposeDisabledReason}
            disabledReason={disposeDisabledReason}
            onClick={() => { devEnvAction.clearError(); setConfirmDisposeEnv(true); }}
          >
            <span>{disposingEnv ? "销毁中…" : "销毁"}</span>
          </ActionButton>
        </div>

        {lastPrepareOpId && (
          <Callout tone="info" title="已提交开发环境准备">
            <div className="ch-btn-group">
              <IdChip value={lastPrepareOpId} label="准备操作" onClick={() => openDevOperation(lastPrepareOpId)} />
              <span className="ch-muted">就绪后可用此操作 ID 启动开发预览。</span>
            </div>
          </Callout>
        )}

        {devEnvCallout && (
          <Callout tone={devEnvCallout.tone} title={devEnvCallout.title}>
            {devEnvCallout.body}
          </Callout>
        )}

        {envError && <ErrorNotice code={envError} prefix="开发环境查询失败" />}
        {!confirmDisposeEnv && devEnvAction.error && (
          <ErrorNotice
            code={devEnvAction.error}
            prefix="开发环境操作失败"
            action={devEnvPending ? (
              <ActionButton
                size="sm"
                disabled={!hub.connectedLive || hub.isBusy(`retry:${devEnvPending.idempotency_key}`)}
                disabledReason={hub.whyCannot(undefined, `retry:${devEnvPending.idempotency_key}`)}
                onClick={() => {
                  void hub.retry(devEnvPending).then(res => {
                    if (res.ok) {
                      devEnvAction.clearError();
                      if (devEnv) loadDevEnv(devEnv.environment_id);
                      refresh();
                    } else if (res.error) {
                      devEnvAction.setError(res.error);
                    }
                  });
                }}
              >
                {hub.isBusy(`retry:${devEnvPending.idempotency_key}`) ? "正在核对…" : "核对结果"}
              </ActionButton>
            ) : undefined}
          />
        )}

        {devEnv && (
          <KeyValueGrid
            items={[
              {
                label: "环境模式",
                value: profileLabels[devEnv.profile_revision] ?? devEnv.profile_revision,
              },
              {
                label: "环境版本",
                value: <span className="ch-mono">r{devEnv.environment_revision}</span>,
              },
              {
                label: "运行服务",
                value: devEnv.services.length > 0
                  ? devEnv.services.join("、")
                  : (devEnv.latest_observation?.runtime_fact?.status === "running" ? "主开发容器" : "—"),
              },
              {
                label: "容器状态",
                value: devEnv.latest_observation?.runtime_fact?.status ?? "尚未检查",
              },
              ...(devEnv.pending_operation_ids.length > 0 ? [{
                label: "进行中操作",
                value: (
                  <div className="ch-btn-group">
                    {devEnv.pending_operation_ids.map(id => (
                      <IdChip key={id} value={id} onClick={() => openDevOperation(id)} />
                    ))}
                  </div>
                ),
              }] : []),
              ...(devEnv.latest_observation?.operation_id ? [{
                label: "最近操作记录",
                value: (
                  <IdChip
                    value={devEnv.latest_observation.operation_id}
                    onClick={() => openDevOperation(devEnv.latest_observation!.operation_id)}
                  />
                ),
              }] : []),
              ...(devEnv.latest_observation?.data_revision || devEnv.data_revision ? [{
                label: "数据版本",
                value: `${devEnv.latest_observation?.data_revision ?? devEnv.data_revision} · v${devEnv.latest_observation?.data_generation ?? devEnv.data_generation}`,
              }] : []),
              ...(devEnv.latest_observation?.migration_revision ? [{
                label: "迁移版本",
                value: devEnv.latest_observation.migration_revision,
              }] : []),
              ...(devEnv.latest_observation?.health_probe || devEnv.latest_observation?.ready_probe ? [{
                label: "健康探针",
                value: [
                  devEnv.latest_observation.health_probe && `${devEnv.latest_observation.health_probe.path || "health"}:${devEnv.latest_observation.health_probe.outcome}`,
                  devEnv.latest_observation.ready_probe && `${devEnv.latest_observation.ready_probe.path || "ready"}:${devEnv.latest_observation.ready_probe.outcome}`,
                ].filter(Boolean).join(" / "),
              }] : []),
            ]}
          />
        )}
        {devEnv?.latest_observation?.failure_code && (
          <Callout tone="warn">最近失败原因：{devEnv.latest_observation.failure_code}</Callout>
        )}
      </div>

      <ConfirmDialog
        open={confirmDisposeEnv && !!devEnv}
        title="确认销毁开发环境？"
        confirmLabel="确认销毁"
        danger
        busy={disposingEnv}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              确定销毁开发环境 <span className="ch-code-inline">{devEnv?.environment_id}</span>？这将停止运行中的容器、清理环境数据并释放主机资源，后续需要调试时需重新准备。
            </p>
            {devEnvAction.error && (
              <ErrorNotice
                code={devEnvAction.error}
                prefix="销毁开发环境失败"
                action={devEnvPending ? (
                  <ActionButton
                    size="sm"
                    disabled={!hub.connectedLive || hub.isBusy(`retry:${devEnvPending.idempotency_key}`)}
                    disabledReason={hub.whyCannot(undefined, `retry:${devEnvPending.idempotency_key}`)}
                    onClick={() => {
                      void hub.retry(devEnvPending).then(res => {
                        if (res.ok) {
                          devEnvAction.clearError();
                          setConfirmDisposeEnv(false);
                          if (devEnv) loadDevEnv(devEnv.environment_id);
                          refresh();
                        } else if (res.error) {
                          devEnvAction.setError(res.error);
                        }
                      });
                    }}
                  >
                    {hub.isBusy(`retry:${devEnvPending.idempotency_key}`) ? "正在核对…" : "核对结果"}
                  </ActionButton>
                ) : undefined}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (!disposingEnv) {
            devEnvAction.clearError();
            setConfirmDisposeEnv(false);
          }
        }}
        onConfirm={() => { void handleConfirmDisposeEnv(); }}
      />
    </div>
  );
}
