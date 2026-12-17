import { useCallback, useEffect, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { IconCheck, IconPlus, IconRefresh, IconSliders, IconTrash } from "./components/Icons";
import { ModelConfigModal } from "./components/ModelConfigModal";
import { ActionButton, Callout, EmptyState, ErrorNotice, StatusBadge, TimeText } from "./components/Primitives";
import { reasoningEffortLabel, serviceTierLabel } from "./lib/modelOptions";
import type { CustomModelSpec, ModelConfigCatalogView, ModelConfigView } from "./types";
import type { Hub } from "./useHub";

const PROTOCOL_LABELS = {
  openai_responses: "Responses API",
  openai_chat_completions: "Chat Completions 兼容",
} as const;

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

function ConfigCard({
  config,
  canManage,
  disabledReason,
  onEdit,
  onSetDefault,
  onDelete,
}: {
  config: ModelConfigView;
  canManage: boolean;
  disabledReason?: string;
  onEdit?: () => void;
  onSetDefault?: () => void;
  onDelete?: () => void;
}) {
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
              {PROTOCOL_LABELS[config.api_protocol]} · r{config.revision}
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
            <ActionButton size="sm" disabled={!canManage} disabledReason={disabledReason} onClick={onSetDefault}>
              设为默认
            </ActionButton>
          )}
          {onEdit && (
            <ActionButton size="sm" disabled={!canManage} disabledReason={disabledReason} onClick={onEdit}>
              编辑配置
            </ActionButton>
          )}
          {onDelete && (
            <ActionButton size="sm" variant="danger" disabled={!canManage} disabledReason={disabledReason} onClick={onDelete}>
              <IconTrash size={12} />
              <span>删除</span>
            </ActionButton>
          )}
        </div>
      </div>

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
    </div>
  );
}

export function ModelConfigPanel({ hub }: { hub: Hub }) {
  const project = hub.snapshot?.project ?? null;
  const route = project
    ? `/api/projects/${encodeURIComponent(project.project_id)}/model-configs`
    : "/api/model-configs";

  const [catalog, setCatalog] = useState<ModelConfigCatalogView | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [modal, setModal] = useState<{ scopeKind: "global" | "project"; existing: ModelConfigView | null } | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<{ scopeKind: "global" | "project"; config: ModelConfigView } | null>(null);
  const [deleting, setDeleting] = useState(false);

  const load = useCallback(async () => {
    if (!hub.generation) return;
    setLoading(true);
    setError("");
    try {
      const next = await hub.query<ModelConfigCatalogView>(route);
      setCatalog(next);
    } catch (reason) {
      if (!sessionChanged(reason)) setError(codeOf(reason));
    } finally {
      setLoading(false);
    }
  }, [hub.generation, route]);

  useEffect(() => {
    void load();
  }, [load]);

  const setDefaultConfig = async (scopeKind: "global" | "project", configId: string | null) => {
    const targetRoute = scopeKind === "project" && project
      ? `/api/projects/${encodeURIComponent(project.project_id)}/model-configs/default`
      : "/api/model-configs/default";
    setError("");
    const outcome = await hub.command(targetRoute, { config_id: configId });
    if (outcome.ok) {
      await load();
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  const confirmDelete = async () => {
    if (!deleteTarget) return;
    const { scopeKind, config } = deleteTarget;
    const targetRoute = scopeKind === "project" && project
      ? `/api/projects/${encodeURIComponent(project.project_id)}/model-configs/${encodeURIComponent(config.config_id)}/delete`
      : `/api/model-configs/${encodeURIComponent(config.config_id)}/delete`;
    setDeleting(true);
    setError("");
    const outcome = await hub.command(targetRoute, { expected_revision: config.revision });
    setDeleting(false);
    setDeleteTarget(null);
    if (outcome.ok) {
      await load();
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  const canManageGlobal = Boolean(hub.writable && catalog?.can_manage_global);
  const globalDisabledReason = !hub.writable
    ? "需保持实时连接且无进行中请求才能保存"
    : !catalog?.can_manage_global
      ? "管理全局模型配置需要至少拥有一个项目的所有者身份"
      : undefined;

  const canManageProject = Boolean(hub.writable && project && catalog?.can_manage_project);
  const projectDisabledReason = !hub.writable
    ? "需保持实时连接且无进行中请求才能保存"
    : !project
      ? "请先选择一个项目"
      : !catalog?.can_manage_project
        ? "缺少当前项目的「管理项目设置与角色」(project.manage) 权限"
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
            支持自定义 Base URL、加密 API Key、OpenAI Responses / Chat Completions 兼容协议、推理强度、服务档位、多模型及 USD/CNY 分档位单价；
            生效优先级始终为：<strong>项目级配置 &gt; 全局配置</strong>。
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
          <ActionButton disabled={loading} onClick={() => void load()}>
            <IconRefresh size={13} />
            <span>{loading ? "加载中…" : "刷新"}</span>
          </ActionButton>
        </div>
      </div>

      {error && <ErrorNotice code={error} prefix="模型配置操作失败" />}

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
                disabled={!canManageProject}
                disabledReason={projectDisabledReason}
                onClick={() => void setDefaultConfig("project", null)}
              >
                清除项目默认配置
              </ActionButton>
            )}
          </div>
        </div>
      )}

      {project && (
        <section className="ch-section">
          <div className="ch-section-head">
            <h2 className="ch-section-title">项目级配置 · {project.name}（优先级高于全局）</h2>
            <span className="ch-muted">{catalog?.project_configs.length ?? 0} 项</span>
          </div>
          {!catalog || catalog.project_configs.length === 0 ? (
            <EmptyState
              icon={<IconSliders size={18} />}
              title="当前项目尚未设置专属模型配置"
              description="未设置项目级配置时自动继承下方全局配置；创建项目配置后将自动优先于全局生效。"
            />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              {catalog.project_configs.map(cfg => (
                <ConfigCard
                  key={cfg.config_id}
                  config={cfg}
                  canManage={canManageProject}
                  disabledReason={projectDisabledReason}
                  onEdit={() => setModal({ scopeKind: "project", existing: cfg })}
                  onSetDefault={() => void setDefaultConfig("project", cfg.config_id)}
                  onDelete={() => setDeleteTarget({ scopeKind: "project", config: cfg })}
                />
              ))}
            </div>
          )}
        </section>
      )}

      <section className="ch-section">
        <div className="ch-section-head">
          <h2 className="ch-section-title">全局配置（所有项目可继承或选用）</h2>
          <span className="ch-muted">{catalog?.global_configs.length ?? 0} 项</span>
        </div>
        {!catalog || catalog.global_configs.length === 0 ? (
          <EmptyState
            icon={<IconSliders size={18} />}
            title="尚无自定义全局配置"
            description="点击「新建全局配置」录入自定义 URL、API Key、模型列表及单价，即时对 API 与 Worker 生效，无需重启。"
          />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {catalog.global_configs.map(cfg => (
              <ConfigCard
                key={cfg.config_id}
                config={cfg}
                canManage={canManageGlobal}
                disabledReason={globalDisabledReason}
                onEdit={() => setModal({ scopeKind: "global", existing: cfg })}
                onSetDefault={() => void setDefaultConfig("global", cfg.config_id)}
                onDelete={() => setDeleteTarget({ scopeKind: "global", config: cfg })}
              />
            ))}
          </div>
        )}
      </section>

      <ConfirmDialog
        open={Boolean(deleteTarget)}
        title="确认删除模型配置？"
        confirmLabel="确认删除配置"
        busy={deleting || hub.busy}
        description={(
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            <p style={{ margin: 0 }}>
              即将删除{deleteTarget?.scopeKind === "project" ? "项目级" : "全局"}模型配置 <strong>{deleteTarget?.config.display_name}</strong>（<span className="ch-code-inline">{deleteTarget?.config.config_id}</span>）。
            </p>
            <p className="ch-muted" style={{ margin: 0 }}>
              删除后会从列表中移除、吊销该配置保存的加密 API Key 并清除对应的默认绑定；历史已完成的 Run 审计记录不受影响。若当前有排队或运行中的 Run 正在使用此配置，服务端会拒绝删除。
            </p>
          </div>
        )}
        onCancel={() => { if (!deleting) setDeleteTarget(null); }}
        onConfirm={() => void confirmDelete()}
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
          onSaved={() => void load()}
          onClose={() => setModal(null)}
        />
      )}
    </div>
  );
}
