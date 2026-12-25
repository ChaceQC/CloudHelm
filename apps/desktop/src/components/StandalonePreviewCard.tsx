import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { shortenId } from "../lib/format";
import {
  environmentEntries, PREVIEW_ACCESS_HINTS, PREVIEW_MODE_LABELS, PREVIEW_PURPOSE_LABELS,
  PREVIEW_REVOCATION_STATES, previewEntryUrl, previewOpenLabel,
} from "../lib/preview";
import { explainCode } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import type { HumanTestEnvironment, HumanTestOptions, PendingCommand, PreviewAccessParameters, Task } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import {
  IconArrowUpRight, IconCheck, IconChevronDown, IconClose, IconCopy, IconEye, IconPlay, IconRefresh, IconSearch,
} from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, StatusBadge, TimeText } from "./Primitives";
import { StandalonePreviewStartForm } from "./StandalonePreviewStartForm";

const rememberedByTask = new Map<string, string[]>();

function rememberEnvironmentId(taskKey: string, environmentId: string): string[] {
  const existing = rememberedByTask.get(taskKey) ?? [];
  const next = [environmentId, ...existing.filter(id => id !== environmentId)].slice(0, 12);
  rememberedByTask.set(taskKey, next);
  return next;
}

function mergeEnvironmentIds(taskKey: string, ids: string[]): string[] {
  const existing = rememberedByTask.get(taskKey) ?? [];
  const merged = [...new Set([...ids, ...existing])].slice(0, 12);
  rememberedByTask.set(taskKey, merged);
  return merged;
}

export function PreviewEntriesSection({
  environment,
  canOpen,
  opening,
  onOpen,
  openDisabledReason,
}: {
  environment: HumanTestEnvironment;
  canOpen?: boolean;
  opening?: boolean;
  onOpen?: () => void;
  openDisabledReason?: string;
}) {
  const entries = environmentEntries(environment);
  const [copiedUrl, setCopiedUrl] = useState("");
  const isLocalDev = environment.client_route === "local_dev_browser";

  useEffect(() => {
    if (!copiedUrl) return;
    const t = setTimeout(() => setCopiedUrl(""), 1400);
    return () => clearTimeout(t);
  }, [copiedUrl]);

  if (entries.length === 0) return null;

  return (
    <div className="ch-field" style={{ gap: 6 }}>
      <span className="ch-field-label">
        预览入口（{entries.length}）
        {entries.length > 1 && canOpen && " · 在预览窗口内可直接切换入口"}
      </span>
      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
        {entries.map(entry => {
          const url = previewEntryUrl(entry);
          const copied = copiedUrl === url;
          return (
            <div
              key={`${entry.name}:${entry.entry_origin}`}
              className="ch-card-subtle"
              style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, flexWrap: "wrap" }}
            >
              <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  <strong style={{ fontSize: 12 }}>{entry.name}</strong>
                  <span className="ch-code-tag">{PREVIEW_MODE_LABELS[entry.mode]}</span>
                  <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>
                    {entry.service}{entry.port > 0 ? `:${entry.port}` : ""}
                  </span>
                  {entry.mode === "api_http" && entry.docs_path && (
                    <span className="ch-code-tag">文档 {entry.docs_path}</span>
                  )}
                </div>
                <span className="ch-mono" style={{ fontSize: 12, overflowWrap: "anywhere", color: "var(--text-secondary)" }}>
                  {url}
                </span>
              </div>
              <div className="ch-btn-group">
                <button
                  type="button"
                  className="ch-btn ch-btn-sm"
                  onClick={() => {
                    void navigator.clipboard?.writeText(url).then(() => setCopiedUrl(url), () => {});
                  }}
                >
                  {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                  <span>{copied ? "已复制" : "复制链接"}</span>
                </button>
                {isLocalDev && environment.state === "ready" && !environment.reason && (
                  <a
                    className="ch-btn ch-btn-sm ch-btn-primary"
                    href={url}
                    target="_blank"
                    rel="noreferrer"
                    style={{ textDecoration: "none" }}
                  >
                    <IconArrowUpRight size={12} />
                    <span>浏览器打开</span>
                  </a>
                )}
                {!isLocalDev && canOpen && onOpen && (
                  <ActionButton
                    size="sm"
                    variant="primary"
                    disabled={opening || !!openDisabledReason}
                    disabledReason={openDisabledReason}
                    onClick={onOpen}
                  >
                    <IconEye size={12} />
                    <span>{opening ? "正在打开…" : previewOpenLabel(entry.mode)}</span>
                  </ActionButton>
                )}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function StandalonePreviewCard({
  hub,
  task,
  options,
  hideStart,
  embedded = false,
}: {
  hub: Hub;
  task: Task;
  options: HumanTestOptions | null;
  hideStart: boolean;
  embedded?: boolean;
}) {
  const identity = hub.identity?.session_id ?? "";
  const project = hub.snapshot?.project.project_id ?? "";
  const canRead = hub.connection === "live" && !!hub.snapshot?.available_actions.includes("resource.read");
  const taskKey = `${project}:${task.task_id}`;
  const scope = JSON.stringify([identity, project, task.task_id, hub.previewRevision]);
  const scopeRef = useRef(scope);
  scopeRef.current = scope;
  const envQuerySeq = useRef(0);

  const [knownIds, setKnownIds] = useState<string[]>(() => rememberedByTask.get(taskKey) ?? []);
  const [selectedEnvId, setSelectedEnvId] = useState<string>(() => rememberedByTask.get(taskKey)?.[0] ?? "");
  const [lookupInput, setLookupInput] = useState("");
  const [startOpen, setStartOpen] = useState(false);
  const [observed, setObserved] = useState<{ envId: string; value: HumanTestEnvironment } | null>(null);
  const [envLoading, setEnvLoading] = useState(false);
  const [envError, setEnvError] = useState("");
  const [confirmRevokeAccess, setConfirmRevokeAccess] = useState(false);
  const [confirmStop, setConfirmStop] = useState(false);
  const [preparingStop, setPreparingStop] = useState(false);

  const previewAction = useCommandAction(hub);
  const opening = previewAction.isRunning("open");
  const revokingAccess = previewAction.isRunning("revoke");
  const stopping = preparingStop || previewAction.isRunning("stop");
  const previewPending: PendingCommand | null = previewAction.pendingConflict
    && hub.pending.some(p => p.idempotency_key === previewAction.pendingConflict?.idempotency_key)
    ? previewAction.pendingConflict
    : null;

  const environment = observed?.envId === selectedEnvId ? observed.value : null;

  const loadEnvironment = (targetId: string) => {
    const clean = targetId.trim();
    if (!clean || !canRead || !hub.generation) return;
    const req = ++envQuerySeq.current;
    const expectedScope = scope;
    setEnvLoading(true);
    setEnvError("");
    void hub.query<HumanTestEnvironment>(
      `/api/preview-environments/${encodeURIComponent(clean)}`,
      () => scopeRef.current === expectedScope && envQuerySeq.current === req,
    ).then(value => {
      if (scopeRef.current === expectedScope && envQuerySeq.current === req) {
        setObserved({ envId: clean, value });
        setKnownIds(rememberEnvironmentId(taskKey, clean));
        setSelectedEnvId(clean);
      }
    }).catch(reason => {
      if (scopeRef.current === expectedScope && envQuerySeq.current === req && !sessionChanged(reason)) {
        setEnvError(codeOf(reason));
      }
    }).finally(() => {
      if (scopeRef.current === expectedScope && envQuerySeq.current === req) setEnvLoading(false);
    });
  };

  useEffect(() => {
    const saved = rememberedByTask.get(taskKey) ?? [];
    setKnownIds(saved);
    setSelectedEnvId(saved[0] ?? "");
    setObserved(null);
    setEnvError("");
    setStartOpen(false);
    setConfirmRevokeAccess(false);
    setConfirmStop(false);
    setPreparingStop(false);
    previewAction.clearError();
    if (!project || !canRead || !hub.generation) return () => { ++envQuerySeq.current; };

    let active = true;
    const expectedScope = scope;
    setEnvLoading(true);
    const listRoute = `/api/projects/${encodeURIComponent(project)}/tasks/${encodeURIComponent(task.task_id)}/preview-environments`;
    void hub.query<HumanTestEnvironment[]>(listRoute, () => active && scopeRef.current === expectedScope).then(
      list => {
        if (!active || scopeRef.current !== expectedScope) return;
        const items = Array.isArray(list) ? list : [];
        const ids = items.map(item => item.environment_id);
        const merged = mergeEnvironmentIds(taskKey, ids);
        setKnownIds(merged);
        const preferred = items.find(item => item.state !== "stopped") ?? items[0];
        if (preferred) {
          setSelectedEnvId(preferred.environment_id);
          setObserved({ envId: preferred.environment_id, value: preferred });
          setEnvLoading(false);
        } else if (saved[0]) {
          loadEnvironment(saved[0]);
        } else {
          setEnvLoading(false);
        }
      },
      () => {
        if (!active || scopeRef.current !== expectedScope) return;
        if (saved[0]) loadEnvironment(saved[0]);
        else setEnvLoading(false);
      },
    );
    return () => { active = false; ++envQuerySeq.current; };
  }, [taskKey, identity, hub.previewRevision, project, canRead, hub.generation]);

  const previewEventCursor = hub.events.find(
    event => event.aggregate_kind === "preview" && event.aggregate_id === selectedEnvId,
  )?.cursor;

  useEffect(() => {
    if (selectedEnvId && previewEventCursor && hub.connection === "live" && canRead) {
      loadEnvironment(selectedEnvId);
    }
  }, [previewEventCursor]);

  const activeStandalone = !!environment && environment.purpose !== "human_test" && environment.state === "ready";
  useLayoutEffect(() => {
    if (activeStandalone) return () => hub.closePreviews();
  }, [selectedEnvId, activeStandalone]);

  const ordinaryDisabledReason = hub.whyCannot("task.command")
    ?? (task.state !== "active" ? "仅进行中的任务可启动临时预览"
      : task.input_status !== "valid" ? "当前任务输入尚未确认有效"
        : task.ordinary_progress_closed || task.cancellation ? "当前任务已停止推进或正在取消" : undefined);

  const revokeLockKey = selectedEnvId ? `preview-env:${selectedEnvId}:revoke` : "preview-env:revoke";
  const stopLockKey = selectedEnvId ? `preview-env:${selectedEnvId}:stop` : "preview-env:stop";
  const canStopEnv = hub.writable && hub.can("operation.stop", stopLockKey) && canRead;
  const stopDisabledReason = hub.whyCannot("operation.stop", stopLockKey) ?? hub.whyCannot("resource.read");

  const renderRetryButton = (onSuccess?: () => void) => {
    if (!previewPending) return undefined;
    const retryLock = `retry:${previewPending.idempotency_key}`;
    const retrying = hub.isBusy(retryLock);
    return (
      <ActionButton
        size="sm"
        disabled={!hub.connectedLive || retrying}
        disabledReason={hub.whyCannot(undefined, retryLock)}
        onClick={() => {
          void hub.retry(previewPending).then(res => {
            if (res.ok) {
              previewAction.clearError();
              onSuccess?.();
              if (selectedEnvId) loadEnvironment(selectedEnvId);
            } else if (res.error) {
              previewAction.setError(res.error);
            }
          });
        }}
      >
        {retrying ? "正在核对…" : "核对结果"}
      </ActionButton>
    );
  };

  const handleRevokeAccess = async () => {
    const authId = environment?.my_authorization_id;
    if (!authId || !selectedEnvId || revokingAccess) return;
    setEnvError("");
    const res = await previewAction.run(
      `/api/preview-authorizations/${encodeURIComponent(authId)}/revoke`,
      {},
      "POST",
      { actionKey: "revoke", lockKey: revokeLockKey },
    );
    if (res.ok) {
      setConfirmRevokeAccess(false);
      hub.closePreviews();
      loadEnvironment(selectedEnvId);
    }
  };

  const handleStop = async () => {
    if (!selectedEnvId || stopping) return;
    setEnvError("");
    previewAction.clearError();
    const encoded = encodeURIComponent(selectedEnvId);
    setPreparingStop(true);
    let params: PreviewAccessParameters;
    try {
      params = await hub.query<PreviewAccessParameters>(`/api/preview-environments/${encoded}/access-request`);
    } catch (reason) {
      setPreparingStop(false);
      if (!sessionChanged(reason)) previewAction.setError(codeOf(reason));
      return;
    }
    setPreparingStop(false);

    const outcome = await previewAction.run(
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
      if (nextEnv) setObserved({ envId: selectedEnvId, value: nextEnv });
      setConfirmStop(false);
      loadEnvironment(selectedEnvId);
    }
  };

  const triggerOpen = () => {
    if (!environment || !hub.generation || opening) return;
    void previewAction.runCustom("open", async () => {
      try {
        await hub.openPreview(environment.environment_id, hub.previewRevision);
        return { ok: true };
      } catch (reason) {
        if (sessionChanged(reason)) return { ok: false };
        return { ok: false, error: codeOf(reason) };
      }
    });
  };

  const revocations = environment?.revocation_status
    ? environment.revocation_status.split(",").filter(Boolean)
    : [];
  const isLocalDev = environment?.client_route === "local_dev_browser";
  const canOpen = environment?.state === "ready" && !environment.reason && !environment.my_authorization_id
    && environment.client_route === "tauri_windows_webview2";
  const openLabel = environment ? previewOpenLabel(environment.preview_mode) : "";

  const content = (
    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <span className="ch-muted" style={{ fontSize: 12 }}>
          临时拉起候选版本或托管开发环境查看运行效果，不计入正式人工测试结论。
        </span>
        {!hideStart && (
          <div className="ch-btn-group">
            <ActionButton
              variant="primary"
              size="sm"
              disabled={!!ordinaryDisabledReason}
              disabledReason={ordinaryDisabledReason}
              onClick={() => setStartOpen(v => !v)}
            >
              <IconPlay size={12} />
              <span>{startOpen ? "收起启动表单" : "启动临时预览"}</span>
            </ActionButton>
          </div>
        )}
      </div>

      {hideStart && (
        <Callout tone="info">当前版本未配置在线预览，请在上方人工测试中核对验收报告与构建产物。</Callout>
      )}

      {!hideStart && startOpen && (
        <StandalonePreviewStartForm
          hub={hub}
          task={task}
          options={options}
          disabledReason={ordinaryDisabledReason}
          onStarted={env => {
            setKnownIds(rememberEnvironmentId(taskKey, env.environment_id));
            setSelectedEnvId(env.environment_id);
            setObserved({ envId: env.environment_id, value: env });
            setEnvError("");
            setStartOpen(false);
          }}
          onCancel={() => setStartOpen(false)}
        />
      )}

      {knownIds.length > 0 && (
        <div className="ch-round-strip" role="tablist" aria-label="本任务临时预览环境">
          {knownIds.map(id => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={selectedEnvId === id}
              className={`ch-round-pill ${selectedEnvId === id ? "active" : ""}`}
              onClick={() => { setSelectedEnvId(id); loadEnvironment(id); }}
            >
              <span className="ch-mono" style={{ fontSize: 12 }}>{shortenId(id, 14, 6)}</span>
            </button>
          ))}
        </div>
      )}

      {envError && <ErrorNotice code={envError} prefix="预览环境查询失败" />}
      {!confirmRevokeAccess && !confirmStop && previewAction.error && (
        <ErrorNotice
          code={previewAction.error}
          prefix="预览环境操作失败"
          action={renderRetryButton()}
        />
      )}

      {selectedEnvId && environment ? (
        <div className="ch-card" style={{ gap: 10 }}>
          <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span className="ch-code-tag">{PREVIEW_PURPOSE_LABELS[environment.purpose] ?? environment.purpose}</span>
              <StatusBadge value={environment.state} />
              <span className="ch-muted" style={{ fontSize: 12 }}>
                {PREVIEW_MODE_LABELS[environment.preview_mode]} · 主入口 {environment.entry_service}
              </span>
              {environment.expires_at && (
                <span className="ch-muted" style={{ fontSize: 12 }}>
                  有效期 <TimeText value={environment.expires_at} mode="countdown" />
                </span>
              )}
            </div>
            <div className="ch-btn-group">
              <ActionButton size="sm" disabled={!canRead || envLoading} onClick={() => loadEnvironment(selectedEnvId)}>
                <IconRefresh size={12} />
                <span>{envLoading ? "刷新中…" : "刷新"}</span>
              </ActionButton>
              {canOpen && (
                <ActionButton
                  size="sm"
                  variant="primary"
                  disabled={!hub.generation || opening}
                  onClick={triggerOpen}
                >
                  <IconEye size={12} />
                  <span>{opening ? "正在打开…" : openLabel}</span>
                </ActionButton>
              )}
              {environment.my_authorization_id && environment.my_access !== "revoking" && (
                <ActionButton
                  size="sm"
                  variant="danger"
                  disabled={!hub.writable || envLoading || revokingAccess}
                  disabledReason={hub.whyCannot(undefined, revokeLockKey)}
                  onClick={() => { previewAction.clearError(); setConfirmRevokeAccess(true); }}
                >
                  {revokingAccess ? "撤销中…" : "撤销访问"}
                </ActionButton>
              )}
              {environment.state !== "stopped" && environment.state !== "stopping" && (
                <ActionButton
                  size="sm"
                  variant="danger"
                  disabled={!canStopEnv || stopping}
                  disabledReason={stopDisabledReason}
                  onClick={() => { previewAction.clearError(); setConfirmStop(true); }}
                >
                  <IconClose size={12} />
                  <span>{stopping ? "正在停止…" : "停止预览"}</span>
                </ActionButton>
              )}
            </div>
          </div>

          {environment.state === "ready" && (
            <Callout tone={environment.reason ? "warn" : "info"}>
              {environment.reason ? `预览入口暂不可用：${environment.reason}`
                : isLocalDev ? "本机开发预览已就绪，可直接点击下方入口链接在浏览器访问。"
                  : environment.my_access ? PREVIEW_ACCESS_HINTS[environment.my_access]
                    : canOpen ? `预览环境已就绪，点击「${openLabel}」即可在新窗口中打开应用。`
                      : "当前安装未启用 Windows 独立预览窗口，请查看下方安全与技术明细中的管理地址。"}
            </Callout>
          )}

          <PreviewEntriesSection
            environment={environment}
            canOpen={canOpen}
            opening={opening}
            onOpen={triggerOpen}
          />

          {/* 折叠收纳安全策略、代理撤销明细、授权 ID 等技术细节 */}
          <details className="ch-disclosure">
            <summary>
              <span>预览安全与技术明细</span>
              <IconChevronDown size={13} />
            </summary>
            <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              <div className="ch-checklist">
                <div className="ch-check-row">
                  <span className="ch-muted">预览环境 ID</span>
                  <IdChip value={environment.environment_id} />
                </div>
                <div className="ch-check-row">
                  <span className="ch-muted">访问策略</span>
                  <span>{isLocalDev ? "本机开发直连" : "隔离代理窗口"}</span>
                </div>
                {environment.preview_mode === "api_http" && (
                  <div className="ch-check-row">
                    <span className="ch-muted">接口路径</span>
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
                  <span className="ch-muted">当前访问授权 ID</span>
                  <IdChip value={environment.my_authorization_id} />
                </div>
                <div className="ch-check-row">
                  <span className="ch-muted">资源占用</span>
                  <IdChip value={environment.resource_reservation_id} />
                </div>
                <div className="ch-check-row">
                  <span className="ch-muted">代理撤销明细</span>
                  <div style={{ display: "flex", gap: 6, flexWrap: "wrap", justifyContent: "flex-end" }}>
                    {revocations.length === 0 ? (
                      <span className="ch-muted">暂无撤销记录</span>
                    ) : revocations.map((val, idx) => (
                      <StatusBadge
                        key={`${val}-${idx}`}
                        value={val}
                        label={PREVIEW_REVOCATION_STATES[val] ?? `待确认 · ${val}`}
                      />
                    ))}
                  </div>
                </div>
                {environment.reason && (
                  <div className="ch-check-row">
                    <span className="ch-muted">状态说明</span>
                    <span>{explainCode(environment.reason).title}</span>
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
        </div>
      ) : (
        <p className="ch-muted" style={{ margin: 0, fontSize: 12 }}>
          {envLoading
            ? "正在读取临时预览状态…"
            : hideStart ? "当前任务没有运行中的临时预览。"
              : "当前没有运行中的临时预览，可点击上方「启动临时预览」快速体验。"}
        </p>
      )}

      <details className="ch-disclosure">
        <summary>
          <span>按预览环境 ID 查询其他实例</span>
          <IconChevronDown size={13} />
        </summary>
        <div className="ch-disclosure-body" style={{ display: "flex", gap: 6 }}>
          <input
            className="ch-input ch-input-mono"
            value={lookupInput}
            onChange={e => setLookupInput(e.target.value)}
            placeholder="输入 preview 环境 ID…"
          />
          <ActionButton
            size="sm"
            disabled={!canRead || !lookupInput.trim() || envLoading}
            disabledReason={hub.whyCannot("resource.read")}
            onClick={() => {
              const target = lookupInput.trim();
              if (target) {
                setLookupInput("");
                loadEnvironment(target);
              }
            }}
          >
            <IconSearch size={12} />
            <span>查询</span>
          </ActionButton>
        </div>
      </details>

      <ConfirmDialog
        open={confirmRevokeAccess}
        title="确认撤销临时预览访问？"
        confirmLabel="确认撤销访问"
        danger
        busy={revokingAccess}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              确定撤销预览环境 <span className="ch-code-inline">{selectedEnvId}</span> 的本次访问授权？撤销后当前链接和预览会话会立即失效，已打开的预览窗口也会关闭。
            </p>
            {previewAction.error && (
              <ErrorNotice
                code={previewAction.error}
                prefix="撤销访问失败"
                action={renderRetryButton(() => { setConfirmRevokeAccess(false); hub.closePreviews(); })}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (!revokingAccess) {
            previewAction.clearError();
            setConfirmRevokeAccess(false);
          }
        }}
        onConfirm={() => { void handleRevokeAccess(); }}
      />

      <ConfirmDialog
        open={confirmStop}
        title="确认停止临时预览？"
        confirmLabel="确认停止预览"
        danger
        busy={stopping}
        description={
          <div className="ch-form-stack">
            <p style={{ margin: 0 }}>
              确定停止预览 <span className="ch-code-inline">{selectedEnvId}</span>？
              {environment?.purpose === "development"
                ? "将撤销预览访问并断开连接。开发环境会继续运行，工作区文件保持不变。"
                : "将撤销预览访问。代理确认连接已断开后，系统会清理本次预览创建的实例。"}
            </p>
            {previewAction.error && (
              <ErrorNotice
                code={previewAction.error}
                prefix="停止预览失败"
                action={renderRetryButton(() => { setConfirmStop(false); hub.closePreviews(); })}
              />
            )}
          </div>
        }
        onCancel={() => {
          if (!stopping) {
            previewAction.clearError();
            setConfirmStop(false);
          }
        }}
        onConfirm={() => { void handleStop(); }}
      />
    </div>
  );

  if (embedded) return content;

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <h3 className="ch-section-title">
          <IconPlay size={14} />
          <span>临时预览（非人测）</span>
        </h3>
      </div>
      {content}
    </section>
  );
}
