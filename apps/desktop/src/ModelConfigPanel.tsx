import { useState } from "react";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { IconCheck, IconChevronDown, IconChevronRight, IconPlus, IconRefresh, IconSliders, IconTrash } from "./components/Icons";
import { ModelConfigModal } from "./components/ModelConfigModal";
import { ActionButton, Callout, EmptyState, ErrorNotice, StatusBadge, TimeText } from "./components/Primitives";
import { apiProtocolLabel, reasoningEffortLabel, serviceTierLabel } from "./lib/modelOptions";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import type { CustomModelSpec, ModelConfigCatalogView, ModelConfigView, PendingCommand } from "./types";
import type { Hub } from "./useHub";
import "./styles/phase4-ops-settings.css";

const EFFECTIVE_REASONS = {
  project_explicit_default: "项目级默认（优先于全局）",
  project_latest_enabled: "项目级已启用配置（自动优先于全局）",
  global_explicit_default: "全局默认（当前项目未覆写）",
  global_latest_enabled: "全局已启用配置（当前项目未覆写）",
} as const;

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

function ConfigCard({
  config,
  canManage,
  disabledReason,
  settingDefault,
  deleting,
  onEdit,
  onSetDefault,
  onDelete,
}: {
  config: ModelConfigView;
  canManage: boolean;
  disabledReason?: string;
  settingDefault?: boolean;
  deleting?: boolean;
  onEdit?: () => void;
  onSetDefault?: () => void;
  onDelete?: () => void;
}) {
  const [tableOpen, setTableOpen] = useState(false);
  const defaultSpec = config.models.find(m => m.model_id === config.default_model_name) ?? config.models[0];
  const otherCount = Math.max(0, config.models.length - 1);

  return (
    <div className="ch-card" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
        <div style={{ display: "flex", flexDirection: "column", gap: 5, minWidth: 0 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
            <strong style={{ fontSize: 14 }}>{config.display_name}</strong>
            <span className="ch-code-inline">{config.config_id}</span>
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

          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", fontSize: 12 }}>
            <span className="ch-muted">
              {apiProtocolLabel(config.api_protocol)} · r{config.revision}
              {config.request_options.reasoning_effort ? ` · 推理 ${reasoningEffortLabel(config.request_options.reasoning_effort)}` : ""}
              {config.request_options.service_tier ? ` · 档位 ${serviceTierLabel(config.request_options.service_tier)}` : ""}
            </span>
            <span className="ch-mono" style={{ wordBreak: "break-all" }}>URL: {config.base_url}</span>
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
          {config.enabled && !config.is_scope_default && onSetDefault && (
            <ActionButton
              size="sm"
              disabled={!canManage || settingDefault}
              disabledReason={disabledReason}
              onClick={onSetDefault}
            >
              {settingDefault ? "设置中…" : "设为默认"}
            </ActionButton>
          )}
          {onEdit && (
            <ActionButton size="sm" disabled={!canManage || deleting} disabledReason={disabledReason} onClick={onEdit}>
              编辑配置
            </ActionButton>
          )}
          {onDelete && (
            <ActionButton
              size="sm"
              variant="danger"
              disabled={!canManage || deleting}
              disabledReason={disabledReason}
              onClick={onDelete}
            >
              <IconTrash size={12} />
              <span>{deleting ? "删除中…" : "删除"}</span>
            </ActionButton>
          )}
        </div>
      </div>

      {/* 默认折叠的紧凑模型与定价摘要条 */}
      <div className="ch-p4-model-summary-strip">
        <div className="ch-p4-model-summary-left">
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
        <button
          type="button"
          className="ch-btn ch-p4-btn-xs ch-btn-ghost"
          aria-expanded={tableOpen}
          onClick={() => setTableOpen(v => !v)}
        >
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
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                      <span className="ch-code-inline">{model.model_id}</span>
                      {model.model_id === config.default_model_name && <span className="ch-code-tag">默认</span>}
                      {model.display_name && model.display_name !== model.model_id && (
                        <span className="ch-muted">{model.display_name}</span>
                      )}
                      {model.default_reasoning_effort && (
                        <span className="ch-code-tag">推理：{reasoningEffortLabel(model.default_reasoning_effort)}</span>
                      )}
                      {model.default_service_tier && (
                        <span className="ch-code-tag">档位：{serviceTierLabel(model.default_service_tier)}</span>
                      )}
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
  const project = hub.snapshot?.project ?? null;
  const route = project
    ? `/api/projects/${encodeURIComponent(project.project_id)}/model-configs`
    : "/api/model-configs";

  const [modal, setModal] = useState<{ scopeKind: "global" | "project"; existing: ModelConfigView | null } | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<{ scopeKind: "global" | "project"; config: ModelConfigView } | null>(null);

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

  const setDefaultConfig = async (scopeKind: "global" | "project", configId: string | null) => {
    const targetRoute = scopeKind === "project" && project
      ? `/api/projects/${encodeURIComponent(project.project_id)}/model-configs/default`
      : "/api/model-configs/default";
    const actionKey = `default:${scopeKind}:${configId ?? "clear"}`;
    const lockKey = scopeKind === "project" && project
      ? `model:project:${project.project_id}:default`
      : "model:global:default";
    const outcome = await defaultAction.run(targetRoute, { config_id: configId }, "POST", {
      actionKey,
      lockKey,
    });
    if (outcome.ok) {
      catalogQuery.reload();
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    const { scopeKind, config } = deleteTarget;
    const targetRoute = scopeKind === "project" && project
      ? `/api/projects/${encodeURIComponent(project.project_id)}/model-configs/${encodeURIComponent(config.config_id)}/delete`
      : `/api/model-configs/${encodeURIComponent(config.config_id)}/delete`;
    const actionKey = `delete:${scopeKind}:${config.config_id}`;
    const lockKey = `model:${scopeKind}:${config.config_id}:delete`;
    const outcome = await deleteAction.run(targetRoute, { expected_revision: config.revision }, "POST", {
      actionKey,
      lockKey,
    });
    if (outcome.ok) {
      setDeleteTarget(null);
      catalogQuery.reload();
    }
  };

  const deleting = deleteTarget
    ? deleteAction.isRunning(`delete:${deleteTarget.scopeKind}:${deleteTarget.config.config_id}`)
    : false;

  const canManageGlobal = Boolean(hub.writable && catalog?.can_manage_global);
  const globalDisabledReason = !hub.writable
    ? "需保持实时连接状态才能保存"
    : !catalog?.can_manage_global
      ? "管理全局模型配置需要至少拥有一个项目的所有者身份"
      : undefined;

  const canManageProject = Boolean(hub.writable && project && catalog?.can_manage_project);
  const projectDisabledReason = !hub.writable
    ? "需保持实时连接状态才能保存"
    : !project
      ? "请先选择一个项目"
      : !catalog?.can_manage_project
        ? "当前账号没有当前项目的「管理项目设置与角色」权限"
        : undefined;

  return (
    <div className="ch-single-pane" style={{ display: "flex", flexDirection: "column", gap: 18 }}>
      <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
        <div>
          <h1 style={{ fontSize: 18, margin: 0, display: "flex", alignItems: "center", gap: 8 }}>
            <IconSliders size={18} />
            <span>自定义模型、接口与价格配置</span>
          </h1>
          <p className="ch-muted" style={{ margin: "4px 0 0" }}>
            项目级配置优先于全局配置生效。
          </p>
        </div>
        <div className="ch-btn-group">
          {project && (
            <ActionButton
              variant="primary"
              disabled={!canManageProject}
              disabledReason={projectDisabledReason}
              onClick={() => setModal({ scopeKind: "project", existing: null })}
            >
              <IconPlus size={13} />
              <span>新建项目配置</span>
            </ActionButton>
          )}
          <ActionButton
            variant={project ? "default" : "primary"}
            disabled={!canManageGlobal}
            disabledReason={globalDisabledReason}
            onClick={() => setModal({ scopeKind: "global", existing: null })}
          >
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
        <ErrorNotice
          tone="warn"
          code={catalogQuery.refreshError}
          prefix="后台刷新模型配置失败（已保留上次结果）"
          action={(
            <button type="button" className="ch-btn ch-btn-sm" onClick={catalogQuery.reload}>
              重试
            </button>
          )}
        />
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
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
            <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <strong style={{ fontSize: 13 }}>
                {project ? `当前项目「${project.name}」生效默认模型` : "全局生效默认模型"}
              </strong>
              <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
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
            <EmptyState
              icon={<IconSliders size={18} />}
              title="当前项目尚未设置专属模型配置"
              description="未设置时默认使用下方全局配置。"
            />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {catalog.project_configs.map(cfg => (
                <ConfigCard
                  key={cfg.config_id}
                  config={cfg}
                  canManage={canManageProject}
                  disabledReason={projectDisabledReason}
                  settingDefault={defaultAction.isRunning(`default:project:${cfg.config_id}`)}
                  deleting={deleteAction.isRunning(`delete:project:${cfg.config_id}`)}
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
          <EmptyState
            icon={<IconSliders size={18} />}
            title="尚无自定义全局配置"
            description="点击「新建全局配置」添加模型接口、密钥与单价。"
          />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {catalog.global_configs.map(cfg => (
              <ConfigCard
                key={cfg.config_id}
                config={cfg}
                canManage={canManageGlobal}
                disabledReason={globalDisabledReason}
                settingDefault={defaultAction.isRunning(`default:global:${cfg.config_id}`)}
                deleting={deleteAction.isRunning(`delete:global:${cfg.config_id}`)}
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
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>
              即将删除{deleteTarget?.scopeKind === "project" ? "项目级" : "全局"}模型配置 <strong>{deleteTarget?.config.display_name}</strong>（<span className="ch-code-inline">{deleteTarget?.config.config_id}</span>）。
            </p>
            <p className="ch-muted" style={{ margin: 0 }}>
              删除后将移除该配置及其 API Key，并清除默认绑定。
            </p>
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
                        if (res.ok) {
                          deleteAction.clearError();
                          setDeleteTarget(null);
                          catalogQuery.reload();
                        } else if (res.error) {
                          deleteAction.setError(res.error);
                        }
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
        onCancel={() => {
          if (!deleting) {
            deleteAction.clearError();
            setDeleteTarget(null);
          }
        }}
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
