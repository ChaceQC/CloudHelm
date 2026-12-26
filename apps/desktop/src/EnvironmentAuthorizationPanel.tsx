import { useState, type FormEvent } from "react";
import { ConfirmDialog } from "./components/ConfirmDialog";
import { IconRefresh } from "./components/Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid } from "./components/Primitives";
import { repositoryLabel } from "./components/ProjectDeliveryFields";
import {
  useEnvironmentAuthorization, type AuthorizationScope, type EnvironmentAuthorization,
} from "./lib/environmentAuthorization";
import { formatBytes, formatLocalTime, shortenId } from "./lib/format";
import { useHubTime } from "./lib/hubTime";
import { useScopedQuery } from "./lib/useScopedQuery";
import type {
  DeploymentPlanPage, ProjectEnvironmentRef, RepositoryListView, RepositoryView,
} from "./types";
import type { Hub } from "./useHub";
import "./styles/environment-authorization.css";

const ACTIONS = [
  ["deploy", "部署"],
  ["restart", "重启"],
  ["rollback", "回滚"],
  ["repair", "修复"],
  ["backup", "自动备份"],
] as const;
const MIB = 1024 * 1024;

export function EnvironmentAuthorizationPanel({ hub }: { hub: Hub }) {
  const [selected, setSelected] = useState("");
  if (!hub.overview || !hub.project) return null;
  const project = hub.project;
  const authorized = hub.availableActions.includes("project.manage") && hub.availableActions.includes("deployment.approve");
  const environments = hub.environments;
  const environment = environments.find(item => item.binding_id === selected) ?? environments[0];

  return (
    <section className="ch-card ch-env-auth">
      <h2 className="ch-section-title">环境预授权</h2>
      {!authorized ? <span className="ch-muted">查看和修改预授权需要项目管理和部署审批两项权限。</span>
        : environment ? (
        <>
          <p className="ch-field-hint">
            每个环境单独保存。项目启用自动部署或自动维护后，只有符合预授权范围的计划才能自动批准；<strong>覆盖业务数据的恢复不纳入预授权，始终需单独人工批准</strong>。
          </p>
          <label className="ch-field">
            <span className="ch-field-label">授权环境</span>
            <select className="ch-select" value={environment.binding_id} onChange={e => setSelected(e.target.value)}>
              {environments.map(env => (
                <option key={env.binding_id} value={env.binding_id}>
                  {env.environment_id || shortenId(env.binding_id)}{env.target_id && ` · 节点 ${env.target_id}`}
                </option>
              ))}
            </select>
          </label>
          <BindingAuthorization
            key={`${hub.generation}:${project.project_id}:${environment.binding_id}`}
            hub={hub} projectId={project.project_id} environment={environment}
          />
        </>
      ) : <span className="ch-muted">请先在「部署」中绑定目标环境。</span>}
    </section>
  );
}

function BindingAuthorization({ hub, projectId, environment }: {
  hub: Hub; projectId: string; environment: ProjectEnvironmentRef;
}) {
  const { query, action, save, lockKey } = useEnvironmentAuthorization(hub, projectId, environment.binding_id);
  const [draft, setDraft] = useState<EnvironmentAuthorization | null>(null);
  const [revokeRevision, setRevokeRevision] = useState<number | null>(null);
  const current = query.data;
  const scope = current?.scope;
  const now = useHubTime(scope ? 15_000 : null);
  const blocked = hub.whyCannot(undefined, lockKey);
  const state = scope ? (Date.parse(scope.expires_at) <= now ? "已过期" : "已授权")
    : current?.revision ? "已撤销" : "未授权";

  return (
    <>
      <div className="ch-section-head">
        <div className="ch-btn-group">
          {current && <strong>{state} · r{current.revision}</strong>}
          {current?.updated_by && <span className="ch-muted">
            {current.updated_by} 于 {formatLocalTime(current.updated_at)} 更新
          </span>}
        </div>
        <ActionButton type="button" size="sm" disabled={query.loading || query.refreshing || action.running}
          onClick={() => { query.reload(); action.clearError(); }}>
          <IconRefresh size={12} />{query.loading || query.refreshing ? "读取中…" : "重新读取"}
        </ActionButton>
      </div>
      {(query.error || query.refreshError) && (
        <ErrorNotice code={query.error || query.refreshError} prefix="读取环境预授权失败" />
      )}
      {scope && <ScopeSummary scope={scope} />}
      {blocked && !action.running && <span className="ch-field-hint">{blocked}，暂时无法修改预授权。</span>}
      {current && !draft && (
        <div className="ch-btn-group">
          <ActionButton type="button" disabled={!!blocked} disabledReason={blocked}
            onClick={() => { action.clearError(); setDraft(current); }}>
            {scope ? "修改预授权" : "设置预授权"}
          </ActionButton>
          {scope && <ActionButton type="button" variant="danger" disabled={!!blocked} disabledReason={blocked}
            onClick={() => setRevokeRevision(current.revision)}>撤销预授权</ActionButton>}
        </div>
      )}
      {draft && (
        <AuthorizationEditor
          hub={hub} draft={draft} busy={action.running}
          blocked={blocked || (draft.revision !== current?.revision ? "预授权已变更，请取消编辑后重新核对。" : undefined)}
          onCancel={() => { action.clearError(); setDraft(null); }}
          onSave={async next => { if (await save(draft.revision, next)) setDraft(null); }}
        />
      )}
      {action.error && <ErrorNotice code={action.error} prefix="更新失败，请重新读取预授权并核对" />}
      {revokeRevision !== null && <ConfirmDialog
        open title="撤销环境预授权" confirmLabel="确认撤销"
        description={`将撤销「${environment.environment_id || environment.binding_id}」的预授权。后续步骤不能继续使用这份授权，已执行的操作不会自动回滚。`}
        busy={action.running} confirmDisabled={!!blocked} confirmDisabledReason={blocked}
        onCancel={() => setRevokeRevision(null)}
        onConfirm={async () => { await save(revokeRevision, null); setRevokeRevision(null); }}
      />}
    </>
  );
}

function ScopeSummary({ scope }: { scope: AuthorizationScope }) {
  const resources = scope.resources;
  return (
    <div className="ch-env-auth-summary">
      <KeyValueGrid items={[
        { label: "仓库", value: <IdChip value={scope.source_id} /> },
        { label: "分支", value: scope.target_branch },
        { label: "允许的操作", value: ACTIONS.filter(([id]) => scope.actions.includes(id)).map(([, name]) => name).join("、") },
        { label: "到期时间（本地）", value: formatLocalTime(scope.expires_at) },
        { label: "配置范围", value: scope.configuration_plan_id
          ? <><span>与计划 </span><IdChip value={scope.configuration_plan_id} /> 一致</>
          : "无运行参数、密钥或外部配置文件" },
        { label: "数据库迁移", value: scope.migration === "alembic" ? "允许 Alembic 迁移" : "不允许迁移" },
      ]} />
      <span className="ch-muted">
        资源上限 · 内存 {resources.memory_mib} MiB · CPU {resources.cpu_millicores} 毫核 ·
        磁盘 <span title={`${resources.disk_bytes} 字节`}>{formatBytes(resources.disk_bytes)}</span> ·
        进程 {resources.pids} · 重执行槽 {resources.heavy_slots} · 预览槽 {resources.preview_slots}
      </span>
    </div>
  );
}

function AuthorizationEditor({ hub, draft, busy, blocked, onCancel, onSave }: {
  hub: Hub; draft: EnvironmentAuthorization; busy: boolean; blocked?: string;
  onCancel: () => void; onSave: (scope: AuthorizationScope) => Promise<void>;
}) {
  const scope = draft.scope;
  const [error, setError] = useState("");
  const repos = useScopedQuery<RepositoryListView>({
    hub, route: `/api/projects/${encodeURIComponent(draft.project_id)}/repositories`,
    deps: [hub.domainRevs.project],
  });
  const source = repos.data?.items[0];

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || blocked || !source) return;
    const values = new FormData(event.currentTarget);
    const actions = ACTIONS.filter(([id]) => values.has(id)).map(([id]) => id);
    const expiry = new Date(String(values.get("expires_at")));
    if (!actions.length) return setError("请至少选择一项允许的操作。");
    if (expiry.getTime() <= hub.now()) return setError("请选一个将来的到期时间。");
    setError("");
    void onSave({
      source_id: source.source.source_id,
      target_branch: String(values.get("target_branch")).trim(),
      actions,
      configuration_plan_id: String(values.get("plan_id")) || null,
      resources: {
        memory_mib: Number(values.get("memory_mib")),
        cpu_millicores: Number(values.get("cpu_millicores")),
        disk_bytes: Math.floor(Number(values.get("disk_mib")) * MIB),
        pids: Number(values.get("pids")),
        heavy_slots: Number(values.get("heavy_slots")),
        preview_slots: Number(values.get("preview_slots")),
      },
      migration: values.has("alembic") ? "alembic" : "none",
      expires_at: expiry.toISOString(),
    });
  }

  return (
    <form onSubmit={submit} className="ch-form-stack">
      {(repos.error || repos.refreshError) && (
        <ErrorNotice code={repos.error || repos.refreshError} prefix="读取仓库失败"
          action={<ActionButton type="button" size="sm" onClick={repos.reload}>重试</ActionButton>} />
      )}
      {!source && !repos.error && <span className="ch-muted">
        {repos.data ? "请先在「代码仓库」中接入项目仓库。" : "正在读取仓库…"}
      </span>}
      {source && <fieldset className="ch-form-stack" disabled={busy || !!blocked}>
        <ScopeFields hub={hub} draft={draft} source={source} />
        <ResourceFields scope={scope} />
        <label className="ch-check">
          <input type="checkbox" name="alembic" defaultChecked={scope?.migration === "alembic"} />
          允许 Alembic 数据库迁移
        </label>
        <label className="ch-field">
          <span className="ch-field-label">到期时间（本地）</span>
          <input type="datetime-local" name="expires_at" className="ch-input" required step="1"
            defaultValue={scope ? formatLocalTime(scope.expires_at).replace(" ", "T") : ""} />
        </label>
      </fieldset>}
      {(error || (blocked && !busy)) && <Callout tone="warn">{blocked || error}</Callout>}
      <div className="ch-btn-group">
        <ActionButton type="submit" variant="primary" disabled={busy || !!blocked || !source}>
          {busy ? "保存中…" : "保存环境预授权"}
        </ActionButton>
        <ActionButton type="button" onClick={onCancel} disabled={busy}>取消编辑</ActionButton>
      </div>
    </form>
  );
}

function ScopeFields({ hub, draft, source }: {
  hub: Hub; draft: EnvironmentAuthorization; source: RepositoryView;
}) {
  const { scope } = draft;
  const plansQuery = useScopedQuery<DeploymentPlanPage>({
    hub,
    route: `/api/projects/${encodeURIComponent(draft.project_id)}/deployment-plans?binding_id=${encodeURIComponent(draft.binding_id)}&limit=50`,
    deps: [hub.domainRevs.deployments],
  });
  const plans = plansQuery.data?.items ?? [];
  const planId = scope?.configuration_plan_id;
  const branch = scope?.target_branch ?? hub.project?.automation?.delivery_policy?.target_branch
    ?? source.target_branch;

  return (
    <>
      <div className="ch-form-row">
        <div className="ch-field">
          <span className="ch-field-label">项目仓库</span>
          <span className="ch-mono">{repositoryLabel(source)} <IdChip value={source.source.source_id} /></span>
        </div>
        <label className="ch-field">
          <span className="ch-field-label">目标分支</span>
          <input className="ch-input" name="target_branch" maxLength={200} defaultValue={branch.replace(/^refs\/heads\//, "")} required />
        </label>
      </div>
      <div className="ch-field">
        <span className="ch-field-label">允许的操作</span>
        <div className="ch-btn-group">
          {ACTIONS.map(([id, label]) => (
            <label key={id} className="ch-check">
              <input type="checkbox" name={id} defaultChecked={scope ? scope.actions.includes(id) : id === "deploy"} />
              {label}
            </label>
          ))}
        </div>
        <span className="ch-field-hint">
          勾选「自动备份」允许按计划自动执行环境备份；修复版本要自动部署需同时允许部署和修复。覆盖业务数据的恢复不纳入预授权，始终需单独人工批准。
        </span>
      </div>
      <label className="ch-field">
        <span className="ch-field-label">配置范围</span>
        <select name="plan_id" className="ch-select" defaultValue={planId ?? ""}>
          <option value="">仅允许无运行参数、密钥和外部配置文件的计划</option>
          {planId && !plans.some(plan => plan.object_id === planId) && <option value={planId}>当前计划 · {planId}</option>}
          {plans.map(plan => (
            <option key={plan.object_id} value={plan.object_id}>
              {plan.task_title || "部署计划"} · {shortenId(plan.object_id)} · {formatLocalTime(plan.created_at)}
            </option>
          ))}
        </select>
        <span className="ch-field-hint">选择已有计划后，只允许服务、配置及绑定版本都与该计划一致的部署。</span>
      </label>
    </>
  );
}

function ResourceFields({ scope }: { scope: AuthorizationScope | null }) {
  const values = scope?.resources;
  const fields = [
    ["memory_mib", "内存（MiB）", values?.memory_mib, 1],
    ["cpu_millicores", "CPU（毫核）", values?.cpu_millicores, 1],
    ["disk_mib", "磁盘（MiB）", values && values.disk_bytes / MIB, 1 / MIB],
    ["pids", "进程数", values?.pids, 1],
    ["heavy_slots", "重执行槽", values?.heavy_slots ?? 0, 0],
    ["preview_slots", "预览槽", values?.preview_slots ?? 0, 0],
  ] as const;
  return (
    <div className="ch-field">
      <strong>资源上限</strong>
      <div className="ch-form-row-3">
        {fields.map(([name, label, value, min]) => (
          <label key={name} className="ch-field">
            <span className="ch-field-label">{label}</span>
            <input className="ch-input" name={name} type="number" min={min} defaultValue={value}
              step={name === "disk_mib" ? "any" : 1} required />
          </label>
        ))}
      </div>
    </div>
  );
}
