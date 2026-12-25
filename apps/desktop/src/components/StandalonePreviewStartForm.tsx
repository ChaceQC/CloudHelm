import { useEffect, useMemo, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import { shortenId } from "../lib/format";
import { PREVIEW_START_HINTS } from "../lib/preview";
import { statusInfo } from "../lib/status";
import { useCommandAction } from "../lib/useCommandAction";
import { mergeItemName } from "../lib/useTaskMergeQueue";
import type {
  DevelopmentEnvironmentListView, DevelopmentEnvironmentView, EnvironmentListView,
  EnvironmentView, HumanTestEnvironment, HumanTestOptions, Task, VerificationListView,
} from "../types";
import type { Hub } from "../useHub";
import { IconChevronDown, IconPlay, IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, SegmentedControl } from "./Primitives";

function parsePreviewParameters(raw: string): { ok: true; value: Record<string, string> } | { ok: false; message: string } {
  const trimmed = raw.trim();
  if (!trimmed) return { ok: true, value: {} };
  const params: Record<string, string> = {};
  for (const line of trimmed.split("\n")) {
    const clean = line.trim();
    if (!clean) continue;
    const eq = clean.indexOf("=");
    if (eq <= 0) {
      return { ok: false, message: `参数格式有误：「${clean}」，请使用每行 KEY=VALUE` };
    }
    const key = clean.slice(0, eq).trim();
    const val = clean.slice(eq + 1);
    if (!key) return { ok: false, message: "参数名不能为空" };
    params[key] = val;
  }
  if (Object.keys(params).length > 64) {
    return { ok: false, message: "自定义预览参数最多支持 64 项" };
  }
  return { ok: true, value: params };
}

export function StandalonePreviewStartForm({
  hub,
  task,
  options,
  disabledReason,
  onStarted,
  onCancel,
}: {
  hub: Hub;
  task: Task;
  options: HumanTestOptions | null;
  disabledReason: string | undefined;
  onStarted: (environment: HumanTestEnvironment) => void;
  onCancel: () => void;
}) {
  const canQuery = hub.connection === "live" && !!hub.snapshot?.available_actions.includes("operation.query");
  const canRead = hub.connection === "live" && !!hub.snapshot?.available_actions.includes("resource.read");
  const route = taskPath(task.task_id);
  const candidates = options?.candidates ?? [];
  const previewable = candidates.filter(item => item.preview_mode !== "none");

  const [mode, setMode] = useState<"candidate" | "development">("candidate");
  const [candidateId, setCandidateId] = useState(previewable[0]?.candidate_id ?? "");
  const [bindingId, setBindingId] = useState("");
  const [parametersText, setParametersText] = useState("");
  const [memoryMibInput, setMemoryMibInput] = useState("");
  const [prepareOpId, setPrepareOpId] = useState("");
  const [selectedDevEnvId, setSelectedDevEnvId] = useState("");
  const [verifiedIds, setVerifiedIds] = useState<string[]>([]);
  const [projectEnvs, setProjectEnvs] = useState<EnvironmentView[]>([]);
  const [devEnvs, setDevEnvs] = useState<DevelopmentEnvironmentView[]>([]);
  const [devEnvReloadTick, setDevEnvReloadTick] = useState(0);
  const [loadingHints, setLoadingHints] = useState(false);
  const [loadingDevEnvs, setLoadingDevEnvs] = useState(false);
  const [devEnvsError, setDevEnvsError] = useState("");
  const [manualDevOpOpen, setManualDevOpOpen] = useState(false);

  const startAction = useCommandAction(hub);
  const startLockKey = `standalone-preview:${task.task_id}:${mode}`;
  const starting = startAction.isRunning("start");

  useEffect(() => {
    if (!canQuery) return;
    let current = true;
    setLoadingHints(true);
    void hub.query<VerificationListView>(`${route}/verifications`, () => current).then(data => {
      const ids = [...new Set(data.items.map(item => item.candidate_id))];
      setVerifiedIds(ids);
      if (!options?.candidates.length && ids.length) setCandidateId(prev => prev || ids[0]);
    }, reason => {
      if (!sessionChanged(reason)) startAction.setError(codeOf(reason));
    }).finally(() => {
      if (current) setLoadingHints(false);
    });
    return () => { current = false; };
  }, [route, canQuery, hub.generation]);

  useEffect(() => {
    if (!canRead || !task.project_id) return;
    let current = true;
    void hub.query<EnvironmentListView>(
      `/api/projects/${encodeURIComponent(task.project_id)}/environments`,
      () => current,
    ).then(
      data => { if (current) setProjectEnvs(data.items ?? []); },
      () => {},
    );
    return () => { current = false; };
  }, [task.project_id, canRead, hub.generation]);

  useEffect(() => {
    if (!canRead || !canQuery || !task.project_id) return;
    let current = true;
    setLoadingDevEnvs(true);
    setDevEnvsError("");
    const devRoute = `/api/projects/${encodeURIComponent(task.project_id)}/tasks/${encodeURIComponent(task.task_id)}/development-environments`;
    void hub.query<DevelopmentEnvironmentListView>(devRoute, () => current).then(
      data => {
        if (!current) return;
        const items = data.items ?? [];
        setDevEnvs(items);
        const preferred = items.find(item => item.state === "ready" && item.latest_observation?.operation_id)
          ?? items.find(item => item.state !== "disposed" && item.latest_observation?.operation_id)
          ?? items.find(item => Boolean(item.latest_observation?.operation_id))
          ?? items[0];
        if (preferred) {
          setSelectedDevEnvId(prev => (prev && items.some(x => x.environment_id === prev) ? prev : preferred.environment_id));
          const opId = preferred.latest_observation?.operation_id ?? "";
          if (opId) setPrepareOpId(prev => prev || opId);
        }
      },
      reason => {
        if (current && !sessionChanged(reason)) setDevEnvsError(codeOf(reason));
      },
    ).finally(() => {
      if (current) setLoadingDevEnvs(false);
    });
    return () => { current = false; };
  }, [task.project_id, task.task_id, canRead, canQuery, hub.generation, devEnvReloadTick]);

  const workItemLabels = useMemo(() => {
    const map = new Map<string, string>();
    for (const wi of task.work_items) {
      map.set(wi.work_item_id, mergeItemName(wi.assignment?.key));
    }
    return map;
  }, [task.work_items]);

  const selectedDevEnv = useMemo(
    () => devEnvs.find(item => item.environment_id === selectedDevEnvId) ?? null,
    [devEnvs, selectedDevEnvId],
  );
  const readyDevEnvs = useMemo(
    () => devEnvs.filter(item => Boolean(item.latest_observation?.operation_id)),
    [devEnvs],
  );

  const parsedParams = useMemo(() => parsePreviewParameters(parametersText), [parametersText]);
  const memoryMib = useMemo(() => {
    const trimmed = memoryMibInput.trim();
    if (!trimmed) return { ok: true as const, value: null };
    if (!/^[0-9]+$/.test(trimmed)) return { ok: false as const, message: "内存上限须为 64～4096 之间的整数（MiB）" };
    const num = Number(trimmed);
    if (!Number.isInteger(num) || num < 64 || num > 4096) {
      return { ok: false as const, message: "内存上限须在 64～4096 MiB 之间" };
    }
    return { ok: true as const, value: num };
  }, [memoryMibInput]);

  const candidateChoices = [
    ...previewable.map(item => {
      const entryInfo = item.entries && item.entries.length > 1
        ? `${item.entries.length} 个入口`
        : item.preview_mode === "api_http" ? "API 预览" : "网页预览";
      return {
        id: item.candidate_id,
        label: `${shortenId(item.label, 12, 6)}（已合入 · ${entryInfo}）`,
      };
    }),
    ...verifiedIds.filter(id => !candidates.some(item => item.candidate_id === id))
      .map(id => ({ id, label: "有验收记录的候选" })),
  ];

  const globalBlocker = options?.unavailable_reason && [
    "formal_preview_not_registered",
    "formal_preview_runner_not_registered",
    "formal_preview_runner_limits_unsupported",
    "preview_clock_unavailable",
  ].includes(options.unavailable_reason) ? options.unavailable_reason : null;
  const selected = candidates.find(item => item.candidate_id === candidateId.trim());
  const startDisabled = disabledReason ?? (mode === "candidate"
    ? selected?.preview_mode === "none" ? PREVIEW_START_HINTS.preview_not_applicable
      : globalBlocker ? PREVIEW_START_HINTS[globalBlocker]
        : !parsedParams.ok ? parsedParams.message
          : !memoryMib.ok ? memoryMib.message : undefined
    : undefined);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (startDisabled || starting) return;
    const isCandidate = mode === "candidate";
    const value = (isCandidate ? candidateId : prepareOpId).trim();
    if (!value) return;
    if (isCandidate && (!parsedParams.ok || !memoryMib.ok)) return;

    const guard = {
      expected_version: task.version,
      expected_control_revision: task.control_revision,
      expected_input_validity_revision: task.input_validity_revision,
    };
    const body = isCandidate ? {
      ...guard,
      candidate_id: value,
      ...(bindingId ? { binding_id: bindingId } : {}),
      ...(parsedParams.ok && Object.keys(parsedParams.value).length > 0 ? { parameters: parsedParams.value } : {}),
      ...(memoryMib.ok && memoryMib.value !== null ? { memory_mib: memoryMib.value } : {}),
    } : {
      ...guard,
      prepare_operation_id: value,
    };
    const outcome = await startAction.run(
      isCandidate ? `${route}/candidate-previews` : `${route}/development-previews`,
      body,
      "POST",
      { actionKey: "start", lockKey: startLockKey },
    );

    if (outcome.ok) {
      const env = outcome.receipt?.result.environment as HumanTestEnvironment | undefined;
      if (env?.environment_id) onStarted(env);
      else onCancel();
    }
  };

  const formatDevEnvOption = (env: DevelopmentEnvironmentView) => {
    const workItemLabel = workItemLabels.get(env.binding.work_item_id) ?? `工作区 ${shortenId(env.workspace_id, 10, 4)}`;
    const stateLabel = statusInfo(env.state).label;
    const servicesText = env.services.length > 0 ? ` · 服务 ${env.services.slice(0, 3).join("/")}` : "";
    const readyHint = env.latest_observation?.operation_id ? "" : "（暂无可用准备操作）";
    return `${workItemLabel} · ${stateLabel}${servicesText}（${shortenId(env.environment_id, 10, 4)}）${readyHint}`;
  };

  return (
    <form className="ch-card-subtle" onSubmit={e => void handleSubmit(e)}>
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <SegmentedControl
          value={mode}
          onChange={next => { setMode(next); startAction.clearError(); }}
          ariaLabel="选择临时预览类型"
          options={[
            { value: "candidate", label: "候选预览" },
            { value: "development", label: "开发预览" },
          ]}
        />
        {mode === "candidate" && loadingHints && <span className="ch-muted">正在读取可用候选…</span>}
        {mode === "development" && (
          <button
            type="button"
            className="ch-btn ch-btn-sm"
            disabled={loadingDevEnvs}
            onClick={() => setDevEnvReloadTick(n => n + 1)}
          >
            <IconRefresh size={11} />
            <span>{loadingDevEnvs ? "读取中…" : "刷新开发环境"}</span>
          </button>
        )}
      </div>

      {mode === "candidate" && globalBlocker && (
        <Callout tone="warn" title={PREVIEW_START_HINTS[globalBlocker] ?? "当前 Hub 尚未就绪正式预览。"}>
          请确认 Hub 预览服务与执行器配置就绪后再启动候选预览。
        </Callout>
      )}

      {mode === "candidate" ? (
        <div className="ch-form-stack">
          {candidateChoices.length > 0 ? (
            <label className="ch-field">
              <span className="ch-field-label">选择候选版本</span>
              <select
                className="ch-select"
                value={candidateChoices.some(item => item.id === candidateId) ? candidateId : ""}
                onChange={e => { if (e.target.value) setCandidateId(e.target.value); }}
              >
                <option value="">请选择本任务候选版本</option>
                {candidateChoices.map(item => (
                  <option key={item.id} value={item.id}>
                    {item.label}（{shortenId(item.id, 12, 5)}）
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <label className="ch-field">
              <span className="ch-field-label">候选版本 ID</span>
              <input
                className="ch-input ch-input-mono"
                value={candidateId}
                onChange={e => setCandidateId(e.target.value)}
                maxLength={160}
                required
                placeholder="输入属于本任务的候选 ID（需支持预览配置）"
              />
            </label>
          )}

          <details className="ch-disclosure">
            <summary>
              <span>高级预览选项（复用环境、内存配额与自定义参数）</span>
              <IconChevronDown size={13} />
            </summary>
            <div className="ch-disclosure-body ch-form-stack">
              {candidateChoices.length > 0 && (
                <label className="ch-field">
                  <span className="ch-field-label">手动指定候选版本 ID（选填）</span>
                  <input
                    className="ch-input ch-input-mono"
                    value={candidateId}
                    onChange={e => setCandidateId(e.target.value)}
                    maxLength={160}
                    placeholder="如需启动其他候选，可直接输入 ID"
                  />
                </label>
              )}
              <div className="ch-form-row">
                <label className="ch-field">
                  <span className="ch-field-label">复用环境绑定（选填）</span>
                  <select
                    className="ch-select"
                    value={bindingId}
                    onChange={e => setBindingId(e.target.value)}
                  >
                    <option value="">不复用项目环境绑定</option>
                    {projectEnvs.map(env => (
                      <option key={env.value.binding_id} value={env.value.binding_id}>
                        {env.value.environment_id} · {env.value.namespace}
                      </option>
                    ))}
                  </select>
                  <span className="ch-field-hint">选择后可复用该环境已托管的密钥与配置文件。</span>
                </label>
                <label className="ch-field">
                  <span className="ch-field-label">内存上限 MiB（选填，64～4096）</span>
                  <input
                    className="ch-input ch-input-mono"
                    inputMode="numeric"
                    value={memoryMibInput}
                    onChange={e => setMemoryMibInput(e.target.value)}
                    placeholder="留空使用默认配置"
                  />
                  {!memoryMib.ok && <span className="ch-field-hint" role="alert">{memoryMib.message}</span>}
                </label>
              </div>
              <label className="ch-field">
                <span className="ch-field-label">自定义预览参数（选填，每行一条 KEY=VALUE）</span>
                <textarea
                  className="ch-textarea ch-input-mono"
                  rows={2}
                  spellCheck={false}
                  value={parametersText}
                  onChange={e => setParametersText(e.target.value)}
                  placeholder={"FEATURE_FLAG=true\nLOG_LEVEL=debug"}
                />
                {!parsedParams.ok && <span className="ch-field-hint" role="alert">{parsedParams.message}</span>}
              </label>
            </div>
          </details>
        </div>
      ) : (
        <div className="ch-form-stack">
          {devEnvsError && <ErrorNotice tone="warn" code={devEnvsError} prefix="读取开发环境列表失败" />}

          {devEnvs.length > 0 ? (
            <>
              <label className="ch-field">
                <span className="ch-field-label">选择已准备的开发环境</span>
                <select
                  className="ch-select"
                  value={selectedDevEnvId}
                  onChange={e => {
                    const envId = e.target.value;
                    setSelectedDevEnvId(envId);
                    const found = devEnvs.find(item => item.environment_id === envId);
                    setPrepareOpId(found?.latest_observation?.operation_id ?? "");
                  }}
                >
                  <option value="">请选择一个开发环境</option>
                  {devEnvs.map(env => (
                    <option key={env.environment_id} value={env.environment_id}>
                      {formatDevEnvOption(env)}
                    </option>
                  ))}
                </select>
                {selectedDevEnv && selectedDevEnv.latest_observation?.operation_id ? (
                  <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", fontSize: 12 }}>
                    <span className="ch-muted">已自动关联准备操作：</span>
                    <IdChip value={selectedDevEnv.latest_observation.operation_id} />
                  </div>
                ) : selectedDevEnv ? (
                  <span className="ch-field-hint" style={{ color: "var(--warn-fg)" }}>
                    该开发环境还没有可用的准备操作记录，请先在工作区抽屉勾选「同时开启预览支持」重新准备。
                  </span>
                ) : (
                  <span className="ch-field-hint">
                    从当前任务的开发环境中选择后会自动带入对应准备操作，无需手动复制 ID。
                  </span>
                )}
              </label>

              <details
                className="ch-disclosure"
                open={manualDevOpOpen || readyDevEnvs.length === 0}
                onToggle={e => setManualDevOpOpen(e.currentTarget.open)}
              >
                <summary>
                  <span>手动输入准备操作 ID（备用）</span>
                  <IconChevronDown size={13} />
                </summary>
                <div className="ch-disclosure-body">
                  <label className="ch-field">
                    <span className="ch-field-label">准备操作 ID</span>
                    <input
                      className="ch-input ch-input-mono"
                      value={prepareOpId}
                      onChange={e => setPrepareOpId(e.target.value)}
                      maxLength={160}
                      placeholder="输入准备开发环境时返回的操作 ID"
                    />
                  </label>
                </div>
              </details>
            </>
          ) : (
            <>
              <Callout tone="info">
                {loadingDevEnvs
                  ? "正在读取当前任务已准备的开发环境…"
                  : "当前任务尚未发现已准备的开发环境。请先在「开发与会话 → 工作区接管」中勾选「同时开启预览支持」并准备环境，或在下方手动输入准备操作 ID。"}
              </Callout>
              <label className="ch-field">
                <span className="ch-field-label">开发环境准备操作 ID（备用手动输入）</span>
                <input
                  className="ch-input ch-input-mono"
                  value={prepareOpId}
                  onChange={e => setPrepareOpId(e.target.value)}
                  maxLength={160}
                  required
                  placeholder="输入准备开发环境时返回的操作 ID"
                />
              </label>
            </>
          )}
        </div>
      )}

      {startAction.error && <ErrorNotice code={startAction.error} prefix="启动预览失败" />}

      <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
        <button type="button" className="ch-btn ch-btn-sm" disabled={starting} onClick={onCancel}>取消</button>
        <ActionButton
          type="submit"
          variant="primary"
          size="sm"
          disabled={!!startDisabled || starting || !(mode === "candidate" ? candidateId.trim() : prepareOpId.trim())}
          disabledReason={startDisabled ?? (!(mode === "candidate" ? candidateId.trim() : prepareOpId.trim())
            ? (mode === "candidate" ? "请选择候选版本" : "请先选择已准备的开发环境")
            : undefined)}
        >
          <IconPlay size={12} />
          <span>{starting ? "正在提交…" : mode === "candidate" ? "启动候选预览" : "启动开发预览"}</span>
        </ActionButton>
      </div>
    </form>
  );
}
