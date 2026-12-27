import { useState } from "react";
import { ConfirmDialog } from "./components/ConfirmDialog";
import {
  IconActivity, IconCheck, IconChevronDown, IconChevronRight, IconClose,
  IconPlus, IconRefresh, IconSliders, IconTrash,
} from "./components/Icons";
import { ModelConfigModal } from "./components/ModelConfigModal";
import { ActionButton, Callout, EmptyState, ErrorNotice, StatusBadge, TimeText } from "./components/Primitives";
import { apiProtocolLabel, reasoningEffortLabel, serviceTierLabel } from "./lib/modelOptions";
import { explainError } from "./lib/status";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import { useUxMode } from "./lib/uxMode";
import type {
  CustomModelSpec, ModelConfigCatalogView, ModelConfigTestResult, ModelConfigView, PendingCommand,
} from "./types";
import type { Hub } from "./useHub";
import "./styles/ops-settings.css";

const EFFECTIVE_REASONS = {
  project_explicit_default: "项目级默认（优先于全局）",
  project_latest_enabled: "项目级已启用配置（自动优先于全局）",
  global_explicit_default: "全局默认（当前项目未覆写）",
  global_latest_enabled: "全局已启用配置（当前项目未覆写）",
} as const;

interface CardTestState {
  testing: boolean;
  result?: ModelConfigTestResult;
  error?: unknown;
}

function formatModelPricing(spec: CustomModelSpec): string {
  const p = spec.pricing;
  if (p.basis === "free") return "免费 / 0 费率";
  if (p.basis === "unpriced") return "未定价（仅记录调用次数，费用待核对）";
  const unit = p.token_unit === 1000000 ? "1M" : String(p.token_unit);
  const short = p.short;
  if (!short) return `${p.currency} / ${unit}`;
  const cachePart = short.cached_input_rate ? ` · 缓存读 ${short.cached_input_rate}` : "";
  const longPart = p.long && p.long_context_threshold_tokens
    ? ` · >${(p.long_context_threshold_tokens / 1000).toFixed(0)}k 阶梯 ${p.long.input_rate}/${p.long.output_rate}`
    : "";
  const multEntries = Object.entries(p.service_tier_multipliers ?? {});
  const multPart = multEntries.length > 0
    ? ` · 档位倍率 ${multEntries.map(([t, m]) => `${t}×${m}`).join("/")}`
    : "";
  return `入 ${short.input_rate} / 出 ${short.output_rate} ${p.currency}/${unit}${cachePart}${longPart}${multPart}`;
}

function formatModelShortRate(spec: CustomModelSpec): string {
  const p = spec.pricing;
  if (p.basis === "free") return "免费";
  if (p.basis === "unpriced") return "未定价";
  const unit = p.token_unit === 1000000 ? "1M" : String(p.token_unit);
  if (!p.short) return `${p.currency}/${unit}`;
  return `入 ${p.short.input_rate} / 出 ${p.short.output_rate} ${p.currency}/${unit}`;
}

function buildDirectTestPayload(config: ModelConfigView): Record<string, unknown> {
  const defaultSpec = config.models.find(m => m.model_id === config.default_model_name) ?? config.models[0];
  const reqOpts: Record<string, unknown> = {
    extra_headers: config.request_options.extra_headers ?? {},
  };
  const effort = defaultSpec?.default_reasoning_effort ?? config.request_options.reasoning_effort;
  const tier = defaultSpec?.default_service_tier ?? config.request_options.service_tier;
  if (effort) reqOpts.reasoning_effort = effort;
  if (tier) reqOpts.service_tier = tier;
  if (config.request_options.temperature != null) reqOpts.temperature = config.request_options.temperature;

  const payload: Record<string, unknown> = {
    api_protocol: config.api_protocol,
    base_url: config.base_url,
    auth_mode: config.auth_mode,
    api_key: null,
    model_name: config.default_model_name || defaultSpec?.model_id || "",
    request_options: reqOpts,
    verify_inference: false,
    timeout_seconds: 10,
  };
  if (config.auth_mode === "secret_store") {
    payload.config_id = config.config_id;
    payload.secret_version_id = config.secret_version_id;
  }
  return payload;
}

function ConfigCard({
  config,
  canManage,
  disabledReason,
  settingDefault,
  deleting,
  testState,
  onTest,
  onClearTest,
  onEdit,
  onSetDefault,
  onDelete,
}: {
  config: ModelConfigView;
  canManage: boolean;
  disabledReason?: string;
  settingDefault?: boolean;
  deleting?: boolean;
  testState?: CardTestState;
  onTest?: () => void;
  onClearTest?: () => void;
  onEdit?: () => void;
  onSetDefault?: () => void;
  onDelete?: () => void;
}) {
  const { isExpert } = useUxMode();
  const [tableOpen, setTableOpen] = useState(false);
  const defaultSpec = config.models.find(m => m.model_id === config.default_model_name) ?? config.models[0];
  const otherCount = Math.max(0, config.models.length - 1);

  const missingSecretForTest = config.auth_mode === "secret_store" && !config.has_secret;
  const testDisabledReason = disabledReason
    ?? (missingSecretForTest ? "该配置尚未保存有效 API Key，请先点击「编辑配置」补充密钥" : undefined);
  const testing = Boolean(testState?.testing);
  const testErrNotice = testState?.error ? explainError(testState.error) : null;

  return (
    <div className="ch-card ch-stack-sm" style={{ gap: 10 }}>
      <div className="ch-row-between ch-row-wrap" style={{ alignItems: "flex-start" }}>
        <div className="ch-stack-xs" style={{ gap: 5, minWidth: 0 }}>
          <div className="ch-row ch-row-wrap">
            <strong style={{ fontSize: 14 }}>{config.display_name}</strong>
            {isExpert && <span className="ch-code-inline">{config.config_id}</span>}
            {config.scope_kind === "project" ? (
              <span className="ch-status info" style={{ height: 20, padding: "0 7px" }}>项目级 · 优先</span>
            ) : (
              <span className="ch-status neutral" style={{ height: 20, padding: "0 7px" }}>全局</span>
            )}
            {config.is_effective_default && (
              <span className="ch-status success" style={{ height: 20, padding: "0 7px" }}>
                <IconCheck size={11} />
                <span>当前生效默认</span>
              </span>
            )}
            {!config.enabled && <StatusBadge value="disabled" />}
          </div>

          <div className="ch-row ch-row-wrap" style={{ gap: 10, fontSize: 12 }}>
            <span className="ch-muted">
              {apiProtocolLabel(config.api_protocol)}
              {isExpert ? ` · r${config.revision}` : ""}
              {config.request_options.reasoning_effort ? ` · 推理 ${reasoningEffortLabel(config.request_options.reasoning_effort)}` : ""}
              {config.request_options.service_tier ? ` · 档位 ${serviceTierLabel(config.request_options.service_tier)}` : ""}
            </span>
            <span className="ch-mono" style={{ wordBreak: "break-all" }}>{config.base_url}</span>
            <span className="ch-muted">
              凭据：{config.auth_mode === "none"
                ? "免密（本地模型）"
                : config.has_secret
                  ? `已加密保存 (${config.key_hint ?? "***"})`
                  : "密钥不可用"}
            </span>
            <span className="ch-muted">更新于 <TimeText value={config.created_at} /></span>
          </div>
        </div>

        <div className="ch-btn-group">
          {onTest && (
            <ActionButton
              size="sm"
              disabled={!canManage || testing || deleting || missingSecretForTest}
              disabledReason={testDisabledReason}
              onClick={onTest}
            >
              <IconActivity size={12} />
              <span>{testing ? "测试中…" : "测试连通性"}</span>
            </ActionButton>
          )}
          {config.enabled && !config.is_scope_default && onSetDefault && (
            <ActionButton size="sm" disabled={!canManage || settingDefault} disabledReason={disabledReason} onClick={onSetDefault}>
              {settingDefault ? "设置中…" : "设为默认"}
            </ActionButton>
          )}
          {onEdit && (
            <ActionButton size="sm" disabled={!canManage || deleting} disabledReason={disabledReason} onClick={onEdit}>
              编辑配置
            </ActionButton>
          )}
          {onDelete && (
            <ActionButton size="sm" variant="danger" disabled={!canManage || deleting} disabledReason={disabledReason} onClick={onDelete}>
              <IconTrash size={12} />
              <span>{deleting ? "删除中…" : "删除"}</span>
            </ActionButton>
          )}
        </div>
      </div>

      {/* 卡片内直测连通性反馈区 */}
      {testing && (
        <Callout tone="info" title="正在探测模型接口连通性…">
          正在使用已保存配置向 {config.base_url} 发起连通性检测，请稍候。
        </Callout>
      )}
      {!testing && testState?.result && (
        <Callout
          tone={testState.result.ok ? "success" : "warn"}
          title={`${testState.result.ok ? "连通成功" : "连通未通过"} · ${testState.result.latency_ms}ms${testState.result.http_status ? ` · HTTP ${testState.result.http_status}` : ""}${testState.result.observed_service_tier ? ` · 档位 ${testState.result.observed_service_tier}` : ""}`}
          action={onClearTest ? (
            <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={onClearTest} aria-label="收起测试结果" title="收起测试结果">
              <IconClose size={12} />
            </button>
          ) : undefined}
        >
          <div className="ch-row ch-row-wrap" style={{ gap: 8 }}>
            <span>{testState.result.message}</span>
            {testState.result.discovered_model_count != null && (
              <span className="ch-code-tag">发现 {testState.result.discovered_model_count} 个模型</span>
            )}
            {testState.result.model_found === true && <span className="ch-code-tag">目标模型可用</span>}
            {testState.result.model_found === false && <span className="ch-code-tag">未在返回列表中找到默认模型</span>}
          </div>
        </Callout>
      )}
      {!testing && testErrNotice && (
        <Callout
          tone="danger"
          title={`测试连通性失败：${testErrNotice.title}`}
          action={onClearTest ? (
            <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={onClearTest} aria-label="收起错误提示" title="收起错误提示">
              <IconClose size={12} />
            </button>
          ) : undefined}
        >
          {testErrNotice.hint ?? "请检查接口地址、网络连通性及 API Key 配置后重试。"}
        </Callout>
      )}

      {/* 默认折叠的紧凑模型与定价摘要条 */}
      <div className="ch-model-summary-strip">
        <div className="ch-model-summary-left">
          <span className="ch-muted">默认模型：</span>
          {defaultSpec ? (
            <>
              <span className="ch-code-inline">{defaultSpec.model_id}</span>
              <span>{formatModelShortRate(defaultSpec)}</span>
            </>
          ) : (
            <span className="ch-muted">无</span>
          )}
          {otherCount > 0 && <span className="ch-code-tag">另有 {otherCount} 个模型</span>}
        </div>
        <button type="button" className="ch-btn ch-btn-xs ch-btn-ghost" aria-expanded={tableOpen} onClick={() => setTableOpen(v => !v)}>
          {tableOpen ? <IconChevronDown size={12} /> : <IconChevronRight size={12} />}
          <span>{tableOpen ? "收起定价明细" : `展开全部模型与定价 (${config.models.length})`}</span>
        </button>
      </div>

      {tableOpen && (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>模型 ID</th>
                <th>上下文 / 最大输出</th>
                <th>定价方式与单价</th>
                <th>匹配策略</th>
              </tr>
            </thead>
            <tbody>
              {config.models.map(model => (
                <tr key={model.model_id}>
                  <td>
                    <div className="ch-row ch-row-wrap" style={{ gap: 6 }}>
                      <span className="ch-code-inline">{model.model_id}</span>
                      {model.model_id === config.default_model_name && <span className="ch-code-tag">默认</span>}
                      {model.display_name && model.display_name !== model.model_id && <span className="ch-muted">{model.display_name}</span>}
                      {model.default_reasoning_effort && <span className="ch-code-tag">推理：{reasoningEffortLabel(model.default_reasoning_effort)}</span>}
                      {model.default_service_tier && <span className="ch-code-tag">档位：{serviceTierLabel(model.default_service_tier)}</span>}
                    </div>
                  </td>
                  <td className="ch-mono">
                    {model.context_window_tokens.toLocaleString()} / {model.max_output_tokens.toLocaleString()}
                  </td>
                  <td>{formatModelPricing(model)}</td>
                  <td><span className="ch-code-tag">{model.response_model_match}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export function ModelConfigPanel({ hub }: { hub: Hub }) {
  const project = hub.project ?? null;
  const route = project
    ? `/api/projects/${encodeURIComponent(project.project_id)}/model-configs`
    : "/api/model-configs";

  const [modal, setModal] = useState<{ scopeKind: "global" | "project"; existing: ModelConfigView | null } | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<{ scopeKind: "global" | "project"; config: ModelConfigView } | null>(null);
  const [testStates, setTestStates] = useState<Record<string, CardTestState>>({});

  const catalogQuery = useScopedQuery<ModelConfigCatalogView>({
    hub,
    route,
    enabled: Boolean(hub.generation),
    resetKey: `${hub.generation ?? ""}\0${route}`,
    deps: [hub.domainRevs.project],
  });

  const defaultAction = useCommandAction(hub);
  const deleteAction = useCommandAction(hub);

  const catalog = catalogQuery.data ?? null;
  const loading = catalogQuery.loading || catalogQuery.refreshing;

  const activePending = (pending: PendingCommand | null) =>
    pending && hub.pending.some(p => p.idempotency_key === pending.idempotency_key) ? pending : null;

  const defaultPending = activePending(defaultAction.pendingConflict);
  const deletePending = activePending(deleteAction.pendingConflict);

  const testCardConnectivity = async (scopeKind: "global" | "project", config: ModelConfigView) => {
    const key = `${scopeKind}:${config.config_id}`;
    const baseRoute = scopeKind === "project" && project
      ? `/api/projects/${encodeURIComponent(project.project_id)}/model-configs`
      : "/api/model-configs";
    setTestStates(prev => ({ ...prev, [key]: { testing: true } }));
    try {
      const result = await hub.submitSecret<ModelConfigTestResult>(
        `${baseRoute}/test`,
        buildDirectTestPayload(config),
      );
      setTestStates(prev => ({ ...prev, [key]: { testing: false, result } }));
    } catch (reason) {
      setTestStates(prev => ({ ...prev, [key]: { testing: false, error: reason } }));
    }
  };

  const clearCardTest = (scopeKind: "global" | "project", configId: string) => {
    const key = `${scopeKind}:${configId}`;
    setTestStates(prev => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
  };

  const setDefaultConfig = async (scopeKind: "global" | "project", configId: string | null) => {
    const targetRoute = scopeKind === "project" && project
      ? `/api/projects/${encodeURIComponent(project.project_id)}/model-configs/default`
      : "/api/model-configs/default";
    const actionKey = `default:${scopeKind}:${configId ?? "clear"}`;
    const lockKey = scopeKind === "project" && project ? `model:project:${project.project_id}:default` : "model:global:default";
    const outcome = await defaultAction.run(targetRoute, { config_id: configId }, "POST", { actionKey, lockKey });
    if (outcome.ok) catalogQuery.reload();
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    const { scopeKind, config } = deleteTarget;
    const targetRoute = scopeKind === "project" && project
      ? `/api/projects/${encodeURIComponent(project.project_id)}/model-configs/${encodeURIComponent(config.config_id)}/delete`
      : `/api/model-configs/${encodeURIComponent(config.config_id)}/delete`;
    const actionKey = `delete:${scopeKind}:${config.config_id}`;
    const lockKey = `model:${scopeKind}:${config.config_id}:delete`;
    const outcome = await deleteAction.run(targetRoute, { expected_revision: config.revision }, "POST", { actionKey, lockKey });
    if (outcome.ok) {
      setDeleteTarget(null);
      catalogQuery.reload();
    }
  };

  const deleting = deleteTarget ? deleteAction.isRunning(`delete:${deleteTarget.scopeKind}:${deleteTarget.config.config_id}`) : false;

  const canManageGlobal = Boolean(hub.writable && catalog?.can_manage_global);
  const globalDisabledReason = !hub.writable
    ? "需保持实时连接状态才能操作"
    : !catalog?.can_manage_global
      ? "管理全局模型配置需要至少拥有一个项目的所有者身份"
      : undefined;

  const canManageProject = Boolean(hub.writable && project && catalog?.can_manage_project);
  const projectDisabledReason = !hub.writable
    ? "需保持实时连接状态才能操作"
    : !project
      ? "请先选择一个项目"
      : !catalog?.can_manage_project
        ? "当前账号没有当前项目的「管理项目设置与角色」权限"
        : undefined;

  return (
    <div className="ch-single-pane ch-stack-lg">
      <div className="ch-row-between ch-row-wrap" style={{ alignItems: "flex-start" }}>
        <div>
          <h1 className="ch-row" style={{ fontSize: 18, margin: 0 }}>
            <IconSliders size={18} />
            <span>模型、接口与价格配置</span>
          </h1>
          <p className="ch-muted" style={{ margin: "4px 0 0" }}>
            项目级配置优先于全局配置生效；可直接在卡片操作栏测试连通性。
          </p>
        </div>
        <div className="ch-btn-group">
          {project && (
            <ActionButton variant="primary" disabled={!canManageProject} disabledReason={projectDisabledReason} onClick={() => setModal({ scopeKind: "project", existing: null })}>
              <IconPlus size={13} />
              <span>新建项目配置</span>
            </ActionButton>
          )}
          <ActionButton variant={project ? "default" : "primary"} disabled={!canManageGlobal} disabledReason={globalDisabledReason} onClick={() => setModal({ scopeKind: "global", existing: null })}>
            <IconPlus size={13} />
            <span>新建全局配置</span>
          </ActionButton>
          <ActionButton disabled={loading} onClick={catalogQuery.reload}>
            <IconRefresh size={13} />
            <span>{loading ? "加载中…" : "刷新"}</span>
          </ActionButton>
        </div>
      </div>

      {catalogQuery.error && <ErrorNotice code={catalogQuery.error} prefix="读取模型配置失败" />}
      {catalogQuery.refreshError && (
        <ErrorNotice tone="warn" code={catalogQuery.refreshError} prefix="后台刷新模型配置失败（已保留上次结果）" action={<button type="button" className="ch-btn ch-btn-sm" onClick={catalogQuery.reload}>重试</button>} />
      )}
      {defaultAction.error && (
        <ErrorNotice
          code={defaultAction.error}
          prefix="设置默认模型失败"
          action={defaultPending ? (
            <ActionButton
              size="sm"
              disabled={!hub.connectedLive || hub.isBusy(`retry:${defaultPending.idempotency_key}`)}
              disabledReason={hub.whyCannot(undefined, `retry:${defaultPending.idempotency_key}`)}
              onClick={() => {
                void hub.retry(defaultPending).then(res => {
                  if (res.ok) { defaultAction.clearError(); catalogQuery.reload(); }
                  else if (res.error) defaultAction.setError(res.error);
                });
              }}
            >
              {hub.isBusy(`retry:${defaultPending.idempotency_key}`) ? "正在核对…" : "核对结果"}
            </ActionButton>
          ) : undefined}
        />
      )}

      {catalog && !catalog.secret_store_ready && (
        <Callout tone="warn" title="服务端加密密钥存储尚未启用">
          在 Hub API 与 Worker 运行环境中设置受保护的 <code>CLOUDHELM_MODEL_SECRET_KEY_FILE</code>（0600 权限、至少 32 字节）后即可在线加密保存 API Key；在此之前仅可配置免密本地模型（Ollama/vLLM）。
        </Callout>
      )}

      {catalog?.effective_default && (
        <div className="ch-budget-card">
          <div className="ch-row-between ch-row-wrap">
            <div className="ch-stack-xs">
              <strong style={{ fontSize: 13 }}>{project ? `当前项目「${project.name}」生效默认模型` : "全局生效默认模型"}</strong>
              <div className="ch-row ch-row-wrap">
                <span className="ch-code-inline">{catalog.effective_default.config_id} (r{catalog.effective_default.revision})</span>
                <span className="ch-code-inline" style={{ fontWeight: 600 }}>{catalog.effective_default.model_name}</span>
                <span className="ch-code-tag">{EFFECTIVE_REASONS[catalog.effective_default.reason]}</span>
              </div>
            </div>
            {project && catalog.project_configs.some(item => item.is_scope_default) && (
              <ActionButton
                size="sm"
                disabled={!canManageProject || defaultAction.isRunning("default:project:clear")}
                disabledReason={projectDisabledReason}
                onClick={() => void setDefaultConfig("project", null)}
              >
                {defaultAction.isRunning("default:project:clear") ? "清除中…" : "清除项目默认配置"}
              </ActionButton>
            )}
          </div>
        </div>
      )}

      {project && (
        <section className="ch-section">
          <div className="ch-section-head">
            <h2 className="ch-section-title">项目级配置 · {project.name}</h2>
            <span className="ch-muted">{catalog?.project_configs.length ?? 0} 项</span>
          </div>
          {!catalog || catalog.project_configs.length === 0 ? (
            <EmptyState icon={<IconSliders size={18} />} title="当前项目尚未设置专属模型配置" description="未设置时默认使用下方全局配置。" />
          ) : (
            <div className="ch-stack">
              {catalog.project_configs.map(cfg => (
                <ConfigCard
                  key={cfg.config_id}
                  config={cfg}
                  canManage={canManageProject}
                  disabledReason={projectDisabledReason}
                  settingDefault={defaultAction.isRunning(`default:project:${cfg.config_id}`)}
                  deleting={deleteAction.isRunning(`delete:project:${cfg.config_id}`)}
                  testState={testStates[`project:${cfg.config_id}`]}
                  onTest={() => void testCardConnectivity("project", cfg)}
                  onClearTest={() => clearCardTest("project", cfg.config_id)}
                  onEdit={() => setModal({ scopeKind: "project", existing: cfg })}
                  onSetDefault={() => void setDefaultConfig("project", cfg.config_id)}
                  onDelete={() => { deleteAction.clearError(); setDeleteTarget({ scopeKind: "project", config: cfg }); }}
                />
              ))}
            </div>
          )}
        </section>
      )}

      <section className="ch-section">
        <div className="ch-section-head">
          <h2 className="ch-section-title">全局配置</h2>
          <span className="ch-muted">{catalog?.global_configs.length ?? 0} 项</span>
        </div>
        {!catalog || catalog.global_configs.length === 0 ? (
          <EmptyState icon={<IconSliders size={18} />} title="尚无自定义全局配置" description="点击「新建全局配置」添加模型接口、密钥与单价。" />
        ) : (
          <div className="ch-stack">
            {catalog.global_configs.map(cfg => (
              <ConfigCard
                key={cfg.config_id}
                config={cfg}
                canManage={canManageGlobal}
                disabledReason={globalDisabledReason}
                settingDefault={defaultAction.isRunning(`default:global:${cfg.config_id}`)}
                deleting={deleteAction.isRunning(`delete:global:${cfg.config_id}`)}
                testState={testStates[`global:${cfg.config_id}`]}
                onTest={() => void testCardConnectivity("global", cfg)}
                onClearTest={() => clearCardTest("global", cfg.config_id)}
                onEdit={() => setModal({ scopeKind: "global", existing: cfg })}
                onSetDefault={() => void setDefaultConfig("global", cfg.config_id)}
                onDelete={() => { deleteAction.clearError(); setDeleteTarget({ scopeKind: "global", config: cfg }); }}
              />
            ))}
          </div>
        )}
      </section>

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="确认删除模型配置？"
        confirmLabel="确认删除配置"
        busy={deleting}
        description={(
          <div className="ch-stack-sm">
            <p style={{ margin: 0 }}>
              即将删除{deleteTarget?.scopeKind === "project" ? "项目级" : "全局"}模型配置 <strong>{deleteTarget?.config.display_name}</strong>（<span className="ch-code-inline">{deleteTarget?.config.config_id}</span>）。
            </p>
            <p className="ch-muted" style={{ margin: 0 }}>删除后将移除该配置及其 API Key，并清除默认绑定。</p>
            {deleteAction.error && (
              <ErrorNotice
                code={deleteAction.error}
                prefix="删除模型配置失败"
                action={deletePending ? (
                  <ActionButton
                    size="sm"
                    disabled={!hub.connectedLive || hub.isBusy(`retry:${deletePending.idempotency_key}`)}
                    disabledReason={hub.whyCannot(undefined, `retry:${deletePending.idempotency_key}`)}
                    onClick={() => {
                      void hub.retry(deletePending).then(res => {
                        if (res.ok) { deleteAction.clearError(); setDeleteTarget(null); catalogQuery.reload(); }
                        else if (res.error) deleteAction.setError(res.error);
                      });
                    }}
                  >
                    {hub.isBusy(`retry:${deletePending.idempotency_key}`) ? "正在核对…" : "核对结果"}
                  </ActionButton>
                ) : undefined}
              />
            )}
          </div>
        )}
        onCancel={() => { if (!deleting) { deleteAction.clearError(); setDeleteTarget(null); } }}
        onConfirm={() => { void confirmDelete(); }}
      />

      {modal && catalog && (
        <ModelConfigModal
          hub={hub}
          scopeKind={modal.scopeKind}
          projectId={modal.scopeKind === "project" ? project?.project_id ?? null : null}
          projectName={modal.scopeKind === "project" ? project?.name ?? null : null}
          existing={modal.existing}
          secretStoreReady={catalog.secret_store_ready}
          officialPresets={catalog.official_presets}
          onSaved={catalogQuery.reload}
          onClose={() => setModal(null)}
        />
      )}
    </div>
  );
}
