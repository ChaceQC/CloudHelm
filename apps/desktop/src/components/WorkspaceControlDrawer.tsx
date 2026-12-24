import { useEffect, useState } from "react";
import type { AgentSummary } from "../agent-contract.generated";
import { codeOf, sessionChanged } from "../api";
import { buildOperationJump, type AppNavigation } from "../lib/navigation";
import type {
  DevelopmentEnvironmentListView,
  DevelopmentEnvironmentView,
  Task,
  WorkspaceHandoffRecord,
  WorkspaceView,
} from "../types";
import type { Hub } from "../useHub";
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

export function WorkspaceControlDrawer({ hub, task, nav, version, item, onRefresh }: DrawerProps) {
  const workspaceId = item.workspace_id;
  const route = `/api/workspaces/${encodeURIComponent(workspaceId ?? "")}`;
  const devEnvListRoute = `/api/projects/${encodeURIComponent(task.project_id)}/tasks/${encodeURIComponent(task.task_id)}/development-environments`;
  const work = task.work_items.find(entry => entry.work_item_id === item.work_item_id);
  const actions = hub.snapshot?.available_actions;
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
  const [handoffError, setHandoffError] = useState("");
  const [envList, setEnvList] = useState<DevelopmentEnvironmentView[]>([]);
  const [envId, setEnvId] = useState("");
  const [devEnv, setDevEnv] = useState<DevelopmentEnvironmentView | null>(null);
  const [resetDataRev, setResetDataRev] = useState("");
  const [previewEnabled, setPreviewEnabled] = useState(false);
  const [lastPrepareOpId, setLastPrepareOpId] = useState("");
  const [envError, setEnvError] = useState("");
  const cursor = hub.events.find(event => event.aggregate_kind === "workspace" && event.aggregate_id === workspaceId)?.cursor;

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
  const taskBlocked = !["active", "draft"].includes(task.state) || task.cancellation || task.ordinary_progress_closed
    ? "当前任务暂时无法继续开发" : undefined;
  const confirmTaskBlocked = !["active", "draft", "paused"].includes(task.state)
    || task.cancellation || task.ordinary_progress_closed
    ? "当前任务暂时无法确认输入" : undefined;
  const progressBlocked = taskBlocked ?? (task.input_status !== "valid" ? "请先核对任务输入"
    : !work || !["ready", "running", "submitted"].includes(work.state)
      || work.assignment?.transferred_to || work.assignment?.key === "integration" ? "当前工作项不可编辑" : undefined);
  const writeDisabled = blocked ?? (guardFields ? undefined : "请等待工作区文件就绪");
  const takeoverDisabled = progressBlocked ?? writeDisabled;
  const confirmDisabled = blocked ?? hub.whyCannot("task.command") ?? confirmTaskBlocked
    ?? (!owner ? "请由交还工作区的用户确认" : undefined);

  const requestHandoff = async (action: "takeover" | "return") => {
    if (!guardFields || !editor) return;
    setHandoffError("");
    const outcome = await hub.command(`${route}/handoffs`, {
      ...guardFields, action, expected_manifest_digest: editor.manifest_digest,
      reason: action === "takeover" ? handoffReason.trim() || "接手修改工作区文件" : "交还工作区给 Agent",
      ...(action === "return" ? { handoff_id: handoffId } : {}),
    });
    if (outcome.ok) {
      const record = outcome.receipt?.result.handoff as WorkspaceHandoffRecord;
      setHandoffId(record.handoff_id);
      setHandoff(record);
      setHandoffReason("");
    } else if (outcome.error) setHandoffError(outcome.error);
    refresh();
  };

  const confirmHandoffInput = async () => {
    if (confirmDisabled || !handoff?.returned?.snapshot) return;
    setHandoffError("");
    const outcome = await hub.command(
      `${route}/handoffs/${encodeURIComponent(handoff.handoff_id)}/confirm-input`,
      { ...version, returned_snapshot: handoff.returned.snapshot },
    );
    if (outcome.error) setHandoffError(outcome.error);
    refresh();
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
    if (!guardFields) return;
    setEnvError("");
    const body = previewEnabled
      ? { ...guardFields, action: "prepare", preview: true }
      : { ...guardFields, action: "prepare" };
    const outcome = await hub.command(`${route}/development-environments`, body);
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
    } else if (outcome.error) setEnvError(outcome.error);
  };

  const controlDevEnv = async (action: "suspend" | "resume" | "reset_data" | "dispose") => {
    if (!guardFields || !devEnv) return;
    setEnvError("");
    const obs = devEnv.latest_observation;
    const dataRev = obs?.data_revision ?? devEnv.data_revision ?? null;
    const dataGen = obs?.data_generation ?? devEnv.data_generation;
    const body: Record<string, unknown> = {
      ...guardFields,
      action,
      expected_environment_revision: devEnv.environment_revision,
    };
    if (dataRev !== null) body.expected_data_revision = dataRev;
    if (typeof dataGen === "number") body.expected_data_generation = dataGen;
    if (action === "reset_data") {
      const targetRev = resetDataRev.trim() || dataRev || "dev-data-r1";
      body.target_data_revision = targetRev;
    }
    const routeSuffix = action === "reset_data" ? "reset-data" : action;
    const outcome = await hub.command(
      `/api/development-environments/${encodeURIComponent(devEnv.environment_id)}/${routeSuffix}`, body,
    );
    if (outcome.ok) {
      loadDevEnv(devEnv.environment_id);
      refresh();
    } else if (outcome.error) setEnvError(outcome.error);
  };

  if (!workspaceId) return <Callout>该工作项还没有工作区。</Callout>;
  if (!canQuery) return <Callout tone="warn">查看工作区需要读取资源和查询操作的权限。</Callout>;
  const environmentDisabled = takeoverDisabled ?? (!agentOwned ? "请等待工作区交还" : undefined);
  return (
    <div className="ch-form-stack">
      <div className="ch-card">
        <div className="ch-section-head">
          <h3 className="ch-section-title"><IconFolder size={14} />工作区交接</h3>
          <div className="ch-btn-group">
            {handoff && <StatusBadge value={handoff.state} />}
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
          <HumanWorkspaceEditor key={handoff.handoff_id} hub={hub} route={route} editor={editor}
            version={version} workspace={workspace} paths={work?.assignment?.writable_globs}
            writeDisabled={writeDisabled ?? progressBlocked} returnDisabled={writeDisabled}
            onRefresh={refresh} onReturn={() => void requestHandoff("return")} />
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
                <ActionButton size="sm" variant="primary" disabled={!!confirmDisabled} disabledReason={confirmDisabled}
                  onClick={() => void confirmHandoffInput()}>确认交还输入</ActionButton>
              )}>
                {owner ? "请核对接手前后的改动。确认后可从原会话继续开发，受影响的候选和验收需重新提交。"
                  : "请由交还工作区的用户核对改动并确认输入。"}
              </Callout>
            ) : task.input_status === "valid" && <Callout>当前开发输入有效。需要继续开发时，可回到原会话启动下一轮。</Callout>}
          </div>
        )}

        {workspace && agentOwned && task.input_status === "valid" && !task.ordinary_progress_closed && (
          <>
            <label className="ch-field">
              <span className="ch-field-label">接手说明（选填）</span>
              <input className="ch-input" maxLength={1024} value={handoffReason} disabled={!!takeoverDisabled}
                placeholder="例如，修改搜索框提示文案" onChange={event => setHandoffReason(event.target.value)} />
            </label>
            <div className="ch-btn-group">
              <ActionButton variant="primary" size="sm" disabled={!!takeoverDisabled} disabledReason={takeoverDisabled}
                onClick={() => void requestHandoff("takeover")}>申请接手此工作区</ActionButton>
              {takeoverDisabled && <span className="ch-muted">{takeoverDisabled}</span>}
            </div>
          </>
        )}
        {handoffError && <ErrorNotice code={handoffError} prefix="交接操作失败" />}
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
            disabled={!!environmentDisabled}
            disabledReason={environmentDisabled}
            onClick={() => void prepareDevEnv()}
          >
            <IconPlay size={11} />
            <span>准备开发环境</span>
          </ActionButton>
          <ActionButton size="sm" disabled={!guardFields || !devEnv} onClick={() => void controlDevEnv("suspend")}>
            <span>暂停</span>
          </ActionButton>
          <ActionButton size="sm" disabled={!!environmentDisabled || !devEnv} onClick={() => void controlDevEnv("resume")}>
            <span>恢复</span>
          </ActionButton>
          <ActionButton size="sm" disabled={!!environmentDisabled || !devEnv} onClick={() => void controlDevEnv("reset_data")}>
            <span>重置数据</span>
          </ActionButton>
          <ActionButton size="sm" variant="danger" disabled={!guardFields || !devEnv} onClick={() => void controlDevEnv("dispose")}>
            <span>销毁</span>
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

        {devEnv && devEnv.state !== "disposed" && (
          <Callout
            tone="warn"
            title="开发环境运行中"
            action={
              <ActionButton
                size="sm"
                variant="danger"
                disabled={!guardFields}
                disabledReason={writeDisabled}
                onClick={() => void controlDevEnv("dispose")}
              >
                销毁并释放资源
              </ActionButton>
            }
          >
            不需要调试时可以销毁开发环境以释放主机资源。
          </Callout>
        )}

        {envError && <ErrorNotice code={envError} prefix="开发环境操作失败" />}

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
    </div>
  );
}
