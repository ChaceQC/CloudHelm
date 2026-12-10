import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { IconFolder, IconPlay, IconRefresh, IconTerminal } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge } from "./Primitives";
import type { AppNavigation } from "../lib/navigation";
import { buildOperationJump } from "../lib/navigation";
import type {
  DevelopmentEnvironmentView,
  Task,
  WorkspaceHandoffRecord,
  WorkspaceView,
} from "../types";
import type { Hub } from "../useHub";

async function sha256HexUtf8(text: string): Promise<{ bytes: number; digest: string }> {
  const encoded = new TextEncoder().encode(text);
  if (!globalThis.crypto?.subtle) {
    throw new Error("当前运行环境不支持浏览器端 SHA-256 校验");
  }
  const buffer = await globalThis.crypto.subtle.digest("SHA-256", encoded);
  const hex = Array.from(new Uint8Array(buffer))
    .map(b => b.toString(16).padStart(2, "0"))
    .join("");
  return { bytes: encoded.length, digest: `sha256:${hex}` };
}

export function WorkspaceControlDrawer({
  hub,
  task,
  nav,
  version,
  suggestedWorkspaceId,
  suggestedInputSetRef,
}: {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  version: {
    expected_version: number;
    expected_control_revision: number;
    expected_input_validity_revision: number;
  };
  suggestedWorkspaceId?: string | null;
  suggestedInputSetRef?: { object_id: string; revision: string } | null;
}) {
  const canRead = !!hub.snapshot?.available_actions.includes("operation.query")
    && hub.snapshot.available_actions.includes("resource.read");
  const canQuery = !!hub.generation && canRead;

  const [workspaceId, setWorkspaceId] = useState(suggestedWorkspaceId ?? "");
  const [workspace, setWorkspace] = useState<WorkspaceView | null>(null);
  const [wsLoading, setWsLoading] = useState(false);
  const [wsError, setWsError] = useState("");
  const [manifestDigest, setManifestDigest] = useState("");

  // InputSet ref used by workspace handoff & dev env commands
  const [inputObjectId, setInputObjectId] = useState(suggestedInputSetRef?.object_id ?? "");
  const [inputRevision, setInputRevision] = useState(suggestedInputSetRef?.revision ?? "1");

  // Handoff state
  const [handoffId, setHandoffId] = useState("");
  const [handoffReason, setHandoffReason] = useState("人工接管排查并修正工作区文件");
  const [handoff, setHandoff] = useState<WorkspaceHandoffRecord | null>(null);
  const [handoffError, setHandoffError] = useState("");

  // Human-owned single-file controlled mutation
  const [filePath, setFilePath] = useState("");
  const [fileContent, setFileContent] = useState("");
  const [createParents, setCreateParents] = useState(false);
  const [expectedFileDigest, setExpectedFileDigest] = useState("");
  const [expectedFileBytes, setExpectedFileBytes] = useState("");
  const [fileError, setFileError] = useState("");

  // Dev environment state
  const [envId, setEnvId] = useState("");
  const [devEnv, setDevEnv] = useState<DevelopmentEnvironmentView | null>(null);
  const [resetDataRev, setResetDataRev] = useState("reference-synthetic-r1");
  const [envError, setEnvError] = useState("");

  useEffect(() => {
    if (suggestedWorkspaceId && !workspaceId) setWorkspaceId(suggestedWorkspaceId);
  }, [suggestedWorkspaceId, workspaceId]);

  useEffect(() => {
    if (suggestedInputSetRef && !inputObjectId) {
      setInputObjectId(suggestedInputSetRef.object_id);
      setInputRevision(suggestedInputSetRef.revision);
    }
  }, [suggestedInputSetRef, inputObjectId]);

  const inputSetRef = inputObjectId.trim() && inputRevision.trim()
    ? { kind: "input_set", object_id: inputObjectId.trim(), revision: inputRevision.trim() }
    : null;

  const loadWorkspace = (targetId = workspaceId.trim()) => {
    if (!canQuery || !targetId) return;
    setWsLoading(true);
    setWsError("");
    void hub.query<WorkspaceView>(`/api/workspaces/${encodeURIComponent(targetId)}`).then(
      value => {
        setWorkspace(value);
        setWsLoading(false);
        if (!manifestDigest && value.workspace.files?.manifest_digest) {
          setManifestDigest(value.workspace.files.manifest_digest);
        }
      },
      reason => {
        setWsLoading(false);
        if (!sessionChanged(reason)) setWsError(codeOf(reason));
      },
    );
  };

  const loadHandoff = (targetWs = workspaceId.trim(), targetHid = handoffId.trim()) => {
    if (!canQuery || !targetWs || !targetHid) return;
    setHandoffError("");
    void hub.query<WorkspaceHandoffRecord>(
      `/api/workspaces/${encodeURIComponent(targetWs)}/handoffs/${encodeURIComponent(targetHid)}`,
    ).then(
      value => setHandoff(value),
      reason => { if (!sessionChanged(reason)) setHandoffError(codeOf(reason)); },
    );
  };

  const loadDevEnv = (targetEnv = envId.trim()) => {
    if (!canQuery || !targetEnv) return;
    setEnvError("");
    void hub.query<DevelopmentEnvironmentView>(
      `/api/development-environments/${encodeURIComponent(targetEnv)}`,
    ).then(
      value => setDevEnv(value),
      reason => { if (!sessionChanged(reason)) setEnvError(codeOf(reason)); },
    );
  };

  const guardFields = workspace && inputSetRef
    ? {
        ...version,
        input_set_ref: inputSetRef,
        expected_workspace_revision: workspace.workspace.binding.workspace_revision,
        expected_write_generation: workspace.workspace.binding.write_generation,
      }
    : null;

  const requestHandoff = async (action: "takeover" | "return") => {
    if (!guardFields || !workspaceId.trim() || !manifestDigest.trim()) return;
    setHandoffError("");
    const body: Record<string, unknown> = {
      ...guardFields,
      action,
      expected_manifest_digest: manifestDigest.trim(),
      reason: handoffReason.trim() || (action === "takeover" ? "人工接管" : "人工归还"),
    };
    if (action === "return") body.handoff_id = handoffId.trim();
    const outcome = await hub.command(`/api/workspaces/${encodeURIComponent(workspaceId.trim())}/handoffs`, body);
    if (outcome.ok) {
      const rec = outcome.receipt?.result?.handoff as WorkspaceHandoffRecord | undefined;
      if (rec?.handoff_id) {
        setHandoffId(rec.handoff_id);
        setHandoff(rec);
      }
      loadWorkspace();
    } else if (outcome.error) {
      setHandoffError(outcome.error);
    }
  };

  const confirmHandoffInput = async () => {
    const returnedSnapshot = handoff?.returned?.snapshot;
    if (!workspaceId.trim() || !handoffId.trim() || !returnedSnapshot) return;
    setHandoffError("");
    const outcome = await hub.command(
      `/api/workspaces/${encodeURIComponent(workspaceId.trim())}/handoffs/${encodeURIComponent(handoffId.trim())}/confirm-input`,
      { ...version, returned_snapshot: returnedSnapshot },
    );
    if (outcome.ok) {
      loadHandoff();
      loadWorkspace();
    } else if (outcome.error) {
      setHandoffError(outcome.error);
    }
  };

  const submitHumanFileWrite = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!guardFields || !workspaceId.trim() || !manifestDigest.trim() || !filePath.trim()) return;
    setFileError("");
    try {
      const { bytes, digest } = await sha256HexUtf8(fileContent);
      const expectedFile = expectedFileDigest.trim()
        ? {
            path: filePath.trim(),
            mode: "100644",
            size_bytes: Number(expectedFileBytes) || 0,
            content_digest: expectedFileDigest.trim(),
          }
        : null;
      const reqBody: Record<string, unknown> = {
        ...guardFields,
        kind: "mutate",
        action: "write",
        path: filePath.trim(),
        expected_manifest_digest: manifestDigest.trim(),
        expected_file: expectedFile,
        replacement: {
          path: filePath.trim(),
          mode: "100644",
          size_bytes: bytes,
          content_digest: digest,
        },
      };
      if (createParents) reqBody.create_parents = true;
      const outcome = await hub.command(
        `/api/workspaces/${encodeURIComponent(workspaceId.trim())}/files`,
        { request: reqBody, content_utf8: fileContent },
      );
      if (outcome.ok) {
        loadWorkspace();
      } else if (outcome.error) {
        setFileError(outcome.error);
      }
    } catch (err) {
      setFileError(codeOf(err));
    }
  };

  const prepareDevEnv = async () => {
    if (!guardFields || !workspaceId.trim()) return;
    setEnvError("");
    const outcome = await hub.command(
      `/api/workspaces/${encodeURIComponent(workspaceId.trim())}/development-environments`,
      { ...guardFields, action: "prepare" },
    );
    if (outcome.ok) {
      const createdId = outcome.receipt?.result?.environment_id;
      if (typeof createdId === "string" && createdId) {
        setEnvId(createdId);
        loadDevEnv(createdId);
      }
    } else if (outcome.error) {
      setEnvError(outcome.error);
    }
  };

  const controlDevEnv = async (action: "suspend" | "resume" | "reset_data" | "dispose") => {
    if (!guardFields || !devEnv) return;
    setEnvError("");
    const obs = devEnv.latest_observation;
    const body: Record<string, unknown> = {
      ...guardFields,
      action,
      expected_environment_revision: devEnv.environment_revision,
      expected_data_revision: obs?.data_revision ?? "reference-synthetic-r1",
      expected_data_generation: obs?.data_generation ?? 0,
    };
    if (action === "reset_data") body.target_data_revision = resetDataRev.trim() || "reference-synthetic-r1";
    const routeSuffix = action === "reset_data" ? "reset-data" : action;
    const outcome = await hub.command(
      `/api/development-environments/${encodeURIComponent(devEnv.environment_id)}/${routeSuffix}`,
      body,
    );
    if (outcome.ok) {
      loadDevEnv(devEnv.environment_id);
    } else if (outcome.error) {
      setEnvError(outcome.error);
    }
  };

  const canWrite = hub.can("workspace.write") && hub.can("task.command");
  const writeDisabled = hub.whyCannot("workspace.write") ?? hub.whyCannot("task.command");

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
      {/* Workspace Binding Lookup */}
      <div className="ch-card">
        <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
          <IconFolder size={14} />
          <strong style={{ fontSize: 13 }}>工作区接管（Handoff）与受控开发环境</strong>
        </div>
        <div className="ch-form-row-3">
          <label className="ch-field">
            <span className="ch-field-label">工作区 ID (`workspace_id`)</span>
            <input
              className="ch-input ch-input-mono"
              value={workspaceId}
              onChange={e => setWorkspaceId(e.target.value)}
              placeholder="点击上方工作区 Diff 可自动带出"
            />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">输入集 ID (`input_set_ref.object_id`)</span>
            <input
              className="ch-input ch-input-mono"
              value={inputObjectId}
              onChange={e => setInputObjectId(e.target.value)}
              placeholder="从 Run 详情或工作项自动填入"
            />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">输入集修订 (`revision`)</span>
            <div style={{ display: "flex", gap: 6 }}>
              <input
                className="ch-input ch-input-mono"
                value={inputRevision}
                onChange={e => setInputRevision(e.target.value)}
                style={{ width: 80 }}
              />
              <ActionButton disabled={!canQuery || wsLoading || !workspaceId.trim()} onClick={() => loadWorkspace()}>
                <IconRefresh size={12} />
                <span>{wsLoading ? "查询中…" : "加载工作区"}</span>
              </ActionButton>
            </div>
          </label>
        </div>

        {wsError && <ErrorNotice code={wsError} prefix="工作区查询失败" />}

        {workspace && (
          <>
            <KeyValueGrid
              items={[
                { label: "工作区版本", value: <span className="ch-mono">r{workspace.workspace.binding.workspace_revision} · gen {workspace.workspace.binding.write_generation}</span> },
                { label: "关联工作项状态", value: <StatusBadge value={workspace.work_item_state} /> },
                { label: "基础 Commit", value: <IdChip value={workspace.workspace.binding.base_commit} /> },
                {
                  label: "在途操作",
                  value: workspace.pending_operation_ids.length === 0 ? "无" : (
                    <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
                      {workspace.pending_operation_ids.map(opId => (
                        <IdChip key={opId} value={opId} onClick={() => nav.openOperation(buildOperationJump(opId, { taskId: task.task_id }))} />
                      ))}
                    </div>
                  ),
                },
              ]}
            />
            <label className="ch-field">
              <span className="ch-field-label">当前期望清单摘要 (`expected_manifest_digest`)</span>
              <input
                className="ch-input ch-input-mono"
                value={manifestDigest}
                onChange={e => setManifestDigest(e.target.value)}
                placeholder="sha256:..."
              />
              <span className="ch-field-hint">默认填充初始化文件摘要；若工作区已有后续变更，请填入最新已知清单摘要。</span>
            </label>
          </>
        )}
      </div>

      {/* Human Handoff Control */}
      <div className="ch-card">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
          <strong style={{ fontSize: 13 }}>人类接管与写入权交还</strong>
          {handoff && <StatusBadge value={handoff.state} />}
        </div>
        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">接管 / 归还说明</span>
            <input className="ch-input" value={handoffReason} onChange={e => setHandoffReason(e.target.value)} />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">接管记录 ID (`handoff_id`)</span>
            <div style={{ display: "flex", gap: 6 }}>
              <input className="ch-input ch-input-mono" value={handoffId} onChange={e => setHandoffId(e.target.value)} placeholder="发起接管后自动填入" />
              <ActionButton size="sm" disabled={!canQuery || !workspaceId.trim() || !handoffId.trim()} onClick={() => loadHandoff()}>
                <span>查询</span>
              </ActionButton>
            </div>
          </label>
        </div>

        <div className="ch-btn-group">
          <ActionButton
            variant="primary"
            size="sm"
            disabled={!canWrite || !guardFields || !manifestDigest.trim()}
            disabledReason={writeDisabled ?? (!guardFields ? "请先加载工作区并确认输入集引用" : !manifestDigest.trim() ? "请填写清单摘要" : undefined)}
            onClick={() => void requestHandoff("takeover")}
          >
            <span>申请人类接管</span>
          </ActionButton>
          <ActionButton
            size="sm"
            disabled={!canWrite || !guardFields || !manifestDigest.trim() || !handoffId.trim()}
            disabledReason={writeDisabled ?? (!handoffId.trim() ? "需已有 handoff_id" : undefined)}
            onClick={() => void requestHandoff("return")}
          >
            <span>归还写入权给 Agent</span>
          </ActionButton>
          <ActionButton
            size="sm"
            disabled={!hub.can("task.command") || !handoff?.returned?.snapshot}
            disabledReason={hub.whyCannot("task.command") ?? (!handoff?.returned?.snapshot ? "需待归还完成并取得 returned.snapshot 后确认" : undefined)}
            onClick={() => void confirmHandoffInput()}
          >
            <span>确认交还输入有效</span>
          </ActionButton>
        </div>

        {handoffError && <ErrorNotice code={handoffError} prefix="接管操作失败" />}

        {handoff && (
          <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", fontSize: 12 }}>
              <IdChip value={handoff.handoff_id} label="Handoff" />
              <StatusBadge value={handoff.state} />
              <span className="ch-muted">接管人：{handoff.human_user_id}</span>
              <span className="ch-muted">变更文件：{handoff.changes.length} 项</span>
            </div>
            {handoff.changes.length > 0 && (
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {handoff.changes.map(c => (
                  <span className="ch-code-inline" key={`${c.kind}:${c.path}`}>{c.kind}: {c.path}</span>
                ))}
              </div>
            )}
          </div>
        )}

        {handoff?.state === "human_owned" && (
          <form onSubmit={submitHumanFileWrite} className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <strong style={{ fontSize: 12 }}>人工接管态受控文件写入（≤ 48 KiB UTF-8）</strong>
            <div className="ch-form-row-3">
              <label className="ch-field">
                <span className="ch-field-label">相对路径</span>
                <input className="ch-input ch-input-mono" value={filePath} onChange={e => setFilePath(e.target.value)} placeholder="backend/app/main.py" required />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">原文件摘要（新建留空）</span>
                <input className="ch-input ch-input-mono" value={expectedFileDigest} onChange={e => setExpectedFileDigest(e.target.value)} placeholder="sha256:..." />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">原文件字节数（新建留空）</span>
                <input className="ch-input ch-input-mono" type="number" min={0} value={expectedFileBytes} onChange={e => setExpectedFileBytes(e.target.value)} />
              </label>
            </div>
            <label className="ch-field">
              <span className="ch-field-label">新文件内容（UTF-8）</span>
              <textarea className="ch-textarea ch-input-mono" rows={4} value={fileContent} onChange={e => setFileContent(e.target.value)} required />
            </label>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 6, fontSize: 12 }}>
                <input type="checkbox" checked={createParents} onChange={e => setCreateParents(e.target.checked)} />
                <span>自动创建不存在的父目录 (`create_parents`)</span>
              </label>
              <ActionButton type="submit" size="sm" variant="primary" disabled={!canWrite || !guardFields || !manifestDigest.trim()}>
                <span>提交受控写入</span>
              </ActionButton>
            </div>
            {fileError && <ErrorNotice code={fileError} prefix="文件写入失败" />}
          </form>
        )}
      </div>

      {/* Development Environment Lifecycle */}
      <div className="ch-card">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}>
          <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
            <IconTerminal size={14} />
            <strong style={{ fontSize: 13 }}>受控开发环境生命周期</strong>
          </div>
          {devEnv && <StatusBadge value={devEnv.state} />}
        </div>

        <div className="ch-form-row">
          <label className="ch-field">
            <span className="ch-field-label">开发环境 ID (`environment_id`)</span>
            <div style={{ display: "flex", gap: 6 }}>
              <input className="ch-input ch-input-mono" value={envId} onChange={e => setEnvId(e.target.value)} placeholder="dev-env-..." />
              <ActionButton size="sm" disabled={!canQuery || !envId.trim()} onClick={() => loadDevEnv()}>
                <span>查询</span>
              </ActionButton>
            </div>
          </label>
          <label className="ch-field">
            <span className="ch-field-label">重置目标数据修订 (`target_data_revision`)</span>
            <input className="ch-input ch-input-mono" value={resetDataRev} onChange={e => setResetDataRev(e.target.value)} />
          </label>
        </div>

        <div className="ch-btn-group">
          <ActionButton
            size="sm"
            variant="primary"
            disabled={!canWrite || !guardFields}
            disabledReason={writeDisabled ?? (!guardFields ? "请先加载工作区与输入集" : undefined)}
            onClick={() => void prepareDevEnv()}
          >
            <IconPlay size={11} />
            <span>准备开发环境</span>
          </ActionButton>
          <ActionButton size="sm" disabled={!hub.can("task.command") || !guardFields || !devEnv} onClick={() => void controlDevEnv("suspend")}>
            <span>暂停 (Suspend)</span>
          </ActionButton>
          <ActionButton size="sm" disabled={!canWrite || !guardFields || !devEnv} onClick={() => void controlDevEnv("resume")}>
            <span>恢复 (Resume)</span>
          </ActionButton>
          <ActionButton size="sm" disabled={!canWrite || !guardFields || !devEnv} onClick={() => void controlDevEnv("reset_data")}>
            <span>重置数据</span>
          </ActionButton>
          <ActionButton size="sm" variant="danger" disabled={!hub.can("task.command") || !guardFields || !devEnv} onClick={() => void controlDevEnv("dispose")}>
            <span>销毁 (Dispose)</span>
          </ActionButton>
        </div>

        {devEnv && devEnv.state !== "disposed" && (
          <Callout
            tone="warn"
            title="构建前提醒：当前工作区开发环境尚未销毁"
            action={
              <ActionButton
                size="sm"
                variant="danger"
                disabled={!hub.can("task.command") || !guardFields}
                disabledReason={hub.whyCannot("task.command") ?? (!guardFields ? "请先加载工作区与输入集" : undefined)}
                onClick={() => void controlDevEnv("dispose")}
              >
                一键销毁以释放构建槽
              </ActionButton>
            }
          >
            仅挂起（suspend）不会释放共享宿主重任务槽；发起候选构建前须先执行销毁（dispose），否则服务端将返回
            {" "}<code>workspace_development_environment_must_be_disposed_before_build</code>。
          </Callout>
        )}

        {envError && <ErrorNotice code={envError} prefix="开发环境操作失败" />}

        {devEnv && (
          <KeyValueGrid
            items={[
              { label: "环境版本", value: <span className="ch-mono">r{devEnv.environment_revision}</span> },
              { label: "数据代次", value: devEnv.latest_observation ? `${devEnv.latest_observation.data_revision} (gen ${devEnv.latest_observation.data_generation})` : "尚未观测" },
              { label: "迁移修订", value: devEnv.latest_observation?.migration_revision ?? "—" },
              { label: "探针状态", value: devEnv.latest_observation ? `health:${devEnv.latest_observation.health_probe?.outcome ?? "—"} / ready:${devEnv.latest_observation.ready_probe?.outcome ?? "—"}` : "—" },
            ]}
          />
        )}
        {devEnv?.latest_observation?.failure_code && (
          <Callout tone="warn">最近观测失败码：{devEnv.latest_observation.failure_code}</Callout>
        )}
      </div>
    </div>
  );
}
