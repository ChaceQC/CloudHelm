import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { shortenId } from "../lib/format";
import {
  environmentEntries, PREVIEW_ACCESS_HINTS, PREVIEW_MODE_LABELS, PREVIEW_PURPOSE_LABELS,
  PREVIEW_REVOCATION_STATES, previewEntryUrl, previewOpenLabel, stopPreviewEnvironment,
} from "../lib/preview";
import type { HumanTestEnvironment, HumanTestOptions, Task } from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconArrowUpRight, IconCheck, IconClose, IconCopy, IconEye, IconPlay, IconRefresh, IconSearch } from "./Icons";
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
        可访问预览入口（{entries.length}）
        {entries.length > 1 && canOpen && " · 在隔离窗口内可直接切换同环境入口"}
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
                  <span className="ch-muted ch-mono" style={{ fontSize: 11 }}>
                    {entry.service}{entry.port > 0 ? `:${entry.port}` : ""}
                  </span>
                  {entry.mode === "api_http" && entry.docs_path && (
                    <span className="ch-code-tag">文档 {entry.docs_path}</span>
                  )}
                  <span className="ch-muted" style={{ fontSize: 11 }}>健康检查 {entry.health_path}</span>
                </div>
                <span className="ch-mono" style={{ fontSize: 11, overflowWrap: "anywhere", color: "var(--text-secondary)" }}>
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
}: {
  hub: Hub;
  task: Task;
  options: HumanTestOptions | null;
  hideStart: boolean;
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
  const [opening, setOpening] = useState(false);
  const [confirmStop, setConfirmStop] = useState(false);
  const [stopping, setStopping] = useState(false);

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
    ?? (task.state !== "active" ? "仅进行中的任务可启动独立预览"
      : task.input_status !== "valid" ? "当前任务输入尚未确认有效"
        : task.ordinary_progress_closed || task.cancellation ? "当前任务已停止推进或正在取消" : undefined);

  const canStopEnv = hub.writable && hub.can("operation.stop") && canRead;
  const stopDisabledReason = hub.whyCannot("operation.stop") ?? hub.whyCannot("resource.read");

  const handleStop = async () => {
    if (!selectedEnvId || stopping) return;
    setConfirmStop(false);
    setStopping(true);
    setEnvError("");
    const result = await stopPreviewEnvironment(hub, selectedEnvId);
    setStopping(false);
    if (result.ok) {
      if (result.environment) setObserved({ envId: selectedEnvId, value: result.environment });
      loadEnvironment(selectedEnvId);
    } else if (result.error) {
      setEnvError(result.error);
    }
  };

  const triggerOpen = () => {
    if (!environment || !hub.generation || opening) return;
    const expectedScope = scope;
    setOpening(true);
    void hub.openPreview(environment.environment_id, hub.previewRevision)
      .catch(reason => {
        if (scopeRef.current === expectedScope && !sessionChanged(reason)) {
          setEnvError(codeOf(reason));
        }
      }).finally(() => {
        if (scopeRef.current === expectedScope) setOpening(false);
      });
  };

  const revocations = environment?.revocation_status
    ? environment.revocation_status.split(",").filter(Boolean)
    : [];
  const isLocalDev = environment?.client_route === "local_dev_browser";
  const canOpen = environment?.state === "ready" && !environment.reason && !environment.my_authorization_id
    && environment.client_route === "tauri_windows_webview2";
  const openLabel = environment ? previewOpenLabel(environment.preview_mode) : "";

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <div>
          <h3 className="ch-section-title">
            <IconPlay size={14} />
            <span>独立预览环境（候选 / 开发预览）</span>
          </h3>
        </div>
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
              <span>{startOpen ? "收起启动表单" : "启动预览"}</span>
            </ActionButton>
          </div>
        )}
      </div>

      {hideStart && (
        <Callout tone="info">当前版本不提供在线预览，请在上方人工测试中核对验证报告与构建产物。</Callout>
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

      <div className="ch-card">
        <div className="ch-form-row" style={{ alignItems: "flex-end" }}>
          <label className="ch-field">
            <span className="ch-field-label">查询或切换预览环境 ID</span>
            <div style={{ display: "flex", gap: 6 }}>
              <input
                className="ch-input ch-input-mono"
                value={lookupInput}
                onChange={e => setLookupInput(e.target.value)}
                placeholder="candidate-preview-... 或开发环境 ID"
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
          </label>
        </div>

        {knownIds.length > 0 && (
          <div className="ch-round-strip" role="tablist" aria-label="本任务独立预览环境">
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

        {envError && <ErrorNotice code={envError} prefix="预览环境操作失败" />}

        {selectedEnvId && environment ? (
          <div className="ch-form-stack">
            <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <IdChip value={environment.environment_id} label="预览环境" />
                <span className="ch-code-tag">{PREVIEW_PURPOSE_LABELS[environment.purpose] ?? environment.purpose}</span>
                {isLocalDev && <span className="ch-code-tag">本机开发直连</span>}
                <StatusBadge value={environment.state} />
              </div>
              <div className="ch-btn-group">
                <ActionButton size="sm" disabled={!canRead || envLoading} onClick={() => loadEnvironment(selectedEnvId)}>
                  <IconRefresh size={12} />
                  <span>{envLoading ? "刷新中…" : "刷新状态"}</span>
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
                    disabled={!hub.writable || envLoading}
                    onClick={() => {
                      void hub.command(
                        `/api/preview-authorizations/${encodeURIComponent(environment.my_authorization_id!)}/revoke`,
                        {},
                      ).then(res => {
                        if (res.ok) {
                          hub.closePreviews();
                          loadEnvironment(selectedEnvId);
                        } else if (res.error) {
                          setEnvError(res.error);
                        }
                      });
                    }}
                  >
                    撤销本次访问
                  </ActionButton>
                )}
                {environment.state !== "stopped" && environment.state !== "stopping" && (
                  <ActionButton
                    size="sm"
                    variant="danger"
                    disabled={!canStopEnv || stopping}
                    disabledReason={stopDisabledReason}
                    onClick={() => setConfirmStop(true)}
                  >
                    <IconClose size={12} />
                    <span>{stopping ? "正在停止…" : "停止预览环境"}</span>
                  </ActionButton>
                )}
              </div>
            </div>

            {environment.state === "ready" && (
              <Callout tone={environment.reason ? "warn" : "info"}>
                {environment.reason ? "预览入口当前不可用，请核对下方原因。"
                  : isLocalDev ? "本机开发预览已就绪，可直接点击下方入口链接在浏览器访问。"
                    : environment.my_access ? PREVIEW_ACCESS_HINTS[environment.my_access]
                      : canOpen ? `预览环境已就绪，点击「${openLabel}」即可在新窗口中验证并访问。`
                        : "当前安装未启用 Windows 独立预览窗口，请通过下方受信管理地址访问。"}
              </Callout>
            )}

            <PreviewEntriesSection
              environment={environment}
              canOpen={canOpen}
              opening={opening}
              onOpen={triggerOpen}
            />

            <div className="ch-checklist">
              <div className="ch-check-row">
                <span className="ch-muted">预览类型</span>
                <span>{PREVIEW_MODE_LABELS[environment.preview_mode]} · 主入口 {environment.entry_service}</span>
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
                <span className="ch-muted">代理撤销状态</span>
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
          </div>
        ) : (
          <p className="ch-muted" style={{ margin: 0 }}>
            {envLoading
              ? "正在查询预览环境状态…"
              : hideStart ? "可输入已有的预览环境 ID 查询状态或停止环境。"
                : "尚未选择预览环境。可点击上方「启动预览」，或输入已有的预览环境 ID 查看与停止。"}
          </p>
        )}
      </div>

      <ConfirmDialog
        open={confirmStop}
        title="确认停止该预览环境？"
        confirmLabel="确认停止预览环境"
        busy={stopping}
        description={
          <p style={{ margin: 0 }}>
            确定停止预览环境 <span className="ch-code-inline">{selectedEnvId}</span>？将关闭预览窗口并释放资源。
          </p>
        }
        onCancel={() => setConfirmStop(false)}
        onConfirm={() => void handleStop()}
      />
    </section>
  );
}
