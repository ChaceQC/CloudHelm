import { shortenId } from "../lib/format";
import { useScopedQuery } from "../lib/useScopedQuery";
import type { ProjectAutomationInput, ProjectAutomationSettings, ProjectDeliveryPolicy, RepositoryListView, RepositoryView } from "../types";
import type { Hub } from "../useHub";
import { ErrorNotice } from "./Primitives";
import { DeploymentResourceFields } from "./DeploymentResourceFields";

const INCIDENT_ACTIONS = [
  ["investigate", "调查故障"],
  ["restart", "重启服务"],
  ["rollback", "回滚版本"],
  ["repair", "创建修复任务"],
] as const;

export function repositoryLabel(item: Pick<RepositoryView, "repository_id" | "repository_url" | "source">) {
  const name = item.repository_url?.replace(/\.git$/i, "").split("/").slice(-2).join("/");
  return name || item.repository_id || item.source.source_id;
}

export function DeliveryDestination({ hub, settings }: { hub: Hub; settings?: ProjectAutomationInput | ProjectAutomationSettings }) {
  const policy = settings?.delivery_policy;
  const ids = settings?.default_deployment_binding_ids ?? [];
  if (!policy || policy.release === "manual") return <strong>开发完成后结束，发布需手动发起。</strong>;
  const condition = policy.release === "after_push" ? "合入并推送成功" : "验收并合入";
  if (!ids.length) return <strong>{condition}后进行发布验证，通过后生成 Release，不部署。</strong>;

  const targets = ids.map(id => {
    const env = hub.environments.find(item => item.binding_id === id);
    return env?.environment_id || id;
  });
  const incidentActions = policy.incident_actions ?? [];
  const investigate = incidentActions.includes("investigate") && settings?.incident_investigation_budget_amount !== "0";
  const autoActions = INCIDENT_ACTIONS
    .filter(([key]) => key !== "investigate" && incidentActions.includes(key))
    .map(([, label]) => label);
  return (
    <>
      <strong>{condition}后进行发布验证，通过后生成 Release，按顺序准备部署计划</strong>
      <span>{targets.join(" → ")}</span>
      <span>{policy.auto_deploy ? "仅符合环境预授权的计划可自动部署，其余需人工审批。" : "每份部署计划都需人工审批。"}</span>
      <span>监测设置 · {policy.monitoring === "environment" ? "部署生效后自动启用环境监测并等待首轮样本" : "不随部署启用监测"}</span>
      <span>自动调查故障 · {investigate
        ? `每起故障总预算 ${settings?.incident_investigation_budget_amount ?? "0"} ${settings?.default_budget_currency ?? "USD"}` : "关闭"}</span>
      {!!autoActions.length && <span>允许自动处置 · {autoActions.join("、")}</span>}
      <span>故障关闭 · {policy.auto_close_resolved_incidents ? "业务持续恢复后自动关闭" : "恢复后等待人工关闭"}</span>
    </>
  );
}

export function ProjectDeliveryFields({ hub, settings, disabled, onChange }: {
  hub: Hub;
  settings: ProjectAutomationSettings;
  disabled: boolean;
  onChange: (patch: Partial<ProjectAutomationSettings>) => void;
}) {
  const project = hub.project!;
  const canReadSource = hub.availableActions.includes("resource.read");
  const repos = useScopedQuery<RepositoryListView>({
    hub,
    route: `/api/projects/${encodeURIComponent(project.project_id)}/repositories`,
    enabled: canReadSource,
    deps: [hub.domainRevs.project],
  });
  const repo = repos.data?.items[0];
  const { delivery_policy: policy, default_deployment_binding_ids: selected } = settings;
  const updatePolicy = (patch: Partial<ProjectDeliveryPolicy>) => onChange({ delivery_policy: { ...policy, ...patch } });
  const environments = new Map(hub.environments.map(o => [o.binding_id, o]));
  const ordered = [...selected, ...Array.from(environments.keys()).filter(id => !selected.includes(id))];

  const move = (from: number, to: number) => {
    const next = [...selected];
    [next[from], next[to]] = [next[to], next[from]];
    onChange({ default_deployment_binding_ids: next });
  };

  return (
    <section className="ch-card ch-delivery-fields">
      <h2 className="ch-section-title">默认交付目标</h2>
      <div className="ch-field">
        <span className="ch-field-label">项目仓库</span>
        {!canReadSource ? <span className="ch-muted">查看仓库需要项目读取权限。</span>
          : repos.error ? <ErrorNotice code={repos.error} prefix="读取项目仓库失败"
              action={<button className="ch-btn ch-btn-sm" type="button" onClick={repos.reload}>重试</button>} />
          : repo ? <span className="ch-mono">{repositoryLabel(repo)} · {repo.target_branch}</span>
          : <span className="ch-muted">{repos.data ? "请在「代码仓库」中接入项目仓库。" : "正在读取仓库…"}</span>}
      </div>
      <label className="ch-field">
        <span className="ch-field-label">默认目标分支</span>
        <input
          className="ch-input ch-input-mono"
          maxLength={200}
          disabled={disabled}
          value={policy.target_branch ?? ""}
          placeholder={repo?.target_branch ?? "使用仓库登记的分支"}
          onChange={e => updatePolicy({ target_branch: e.target.value || null })}
        />
        <span className="ch-field-hint">可填分支名或 refs/heads/ 开头的完整引用。留空时使用仓库登记的分支。</span>
      </label>
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">自动验收</span>
          <select className="ch-select" disabled={disabled} value={policy.acceptance}
            onChange={e => updatePolicy({ acceptance: e.target.value as ProjectDeliveryPolicy["acceptance"] })}>
            <option value="project">按项目声明验收</option>
            <option value="required">项目必须声明验收项</option>
          </select>
        </label>
        <label className="ch-field">
          <span className="ch-field-label">发布条件</span>
          <select className="ch-select" disabled={disabled} value={policy.release}
            onChange={e => updatePolicy({ release: e.target.value as ProjectDeliveryPolicy["release"] })}>
            <option value="after_acceptance">验收、合入后自动发布</option>
            <option value="after_push">合入并推送成功后自动发布</option>
            <option value="manual">开发完成后手动发布</option>
          </select>
          {policy.release === "after_push" && <span className="ch-field-hint">仓库默认分支可在「代码仓库」开启自动推送。其他分支请在任务完成报告中点「推送远端」。</span>}
        </label>
      </div>
      <div className="ch-field">
        <span className="ch-field-label">部署环境与顺序</span>
        <span className="ch-field-hint">
          {ordered.length ? "按勾选顺序排列，最多选择 32 个环境。" : "尚未绑定环境。"}未选择环境时不部署。
        </span>
        {ordered.map((id, index) => {
          const env = environments.get(id);
          const checked = index < selected.length;
          const name = env?.environment_id || id;
          return (
            <div className="ch-check-row" key={id}>
              <label className="ch-check">
                <input type="checkbox" disabled={disabled || (!checked && selected.length >= 32)} checked={checked}
                  onChange={() => onChange({
                    default_deployment_binding_ids: checked ? selected.filter(value => value !== id) : [...selected, id],
                  })} />
                <span>
                  <strong>{checked && `${index + 1}. `}{name}</strong>
                  <span className="ch-muted">
                    {env?.target_id && ` · 节点 ${env.target_id}`}{env ? ` · ${shortenId(id, 10, 4)}` : " · 未找到绑定"}
                  </span>
                </span>
              </label>
              {checked && selected.length > 1 && (
                <div className="ch-btn-group">
                  <button type="button" className="ch-btn ch-btn-sm" disabled={disabled || index === 0}
                    aria-label={`上移 ${name}`} onClick={() => move(index, index - 1)}>上移</button>
                  <button type="button" className="ch-btn ch-btn-sm" disabled={disabled || index === selected.length - 1}
                    aria-label={`下移 ${name}`} onClick={() => move(index, index + 1)}>下移</button>
                </div>
              )}
            </div>
          );
        })}
      </div>
      <DeploymentResourceFields
        title="首次部署的默认配额"
        value={policy.default_resources}
        onChange={default_resources => updatePolicy({ default_resources })}
        optional disabled={disabled}
      />
      <span className="ch-field-hint">已有配置的环境沿用自己的配额。新环境没有默认配额时，生成计划前会提示填写。</span>
      <label className="ch-check">
        <input type="checkbox" disabled={disabled} checked={policy.auto_deploy}
          onChange={e => updatePolicy({ auto_deploy: e.target.checked })} />
        允许在环境预授权范围内自动部署
      </label>
      <span className="ch-field-hint">每个环境需单独授权。没有匹配的有效预授权时，部署计划仍需人工审批。</span>
      <label className="ch-field">
        <span className="ch-field-label">部署后的监测</span>
        <select className="ch-select" disabled={disabled} value={policy.monitoring}
          onChange={e => updatePolicy({ monitoring: e.target.value as ProjectDeliveryPolicy["monitoring"] })}>
          <option value="disabled">不随部署启用监测</option>
          <option value="environment">使用环境监测策略</option>
        </select>
        <span className="ch-field-hint">启用后，部署确认生效时会自动启动该环境的监测策略并等待首轮有效样本；缺少探针或入口不匹配时会提示监测缺口。</span>
      </label>
      <div className="ch-field">
        <span className="ch-field-label">允许自动处理故障的方式</span>
        <div className="ch-btn-group">
          {INCIDENT_ACTIONS.map(([action, label]) => (
            <label key={action} className="ch-check">
              <input type="checkbox" disabled={disabled} checked={policy.incident_actions.includes(action)}
                onChange={e => updatePolicy({
                  incident_actions: e.target.checked
                    ? [...policy.incident_actions, action]
                    : policy.incident_actions.filter(item => item !== action),
                })} />
              {label}
            </label>
          ))}
        </div>
        <span className="ch-field-hint">
          自动调查需要可用模型和大于 0 的预算，同一故障的后续手动调查沿用原预算。勾选的重启、回滚和修复动作会在满足安全条件和次数上限时自动推进，否则停止并通知处理人。
        </span>
      </div>
      <label className="ch-check">
        <input
          type="checkbox"
          disabled={disabled}
          checked={Boolean(policy.auto_close_resolved_incidents)}
          onChange={e => updatePolicy({ auto_close_resolved_incidents: e.target.checked })}
        />
        业务持续恢复后自动关闭事故
      </label>
      <span className="ch-field-hint">
        开启后，所有必需探针通过恢复观察窗口且无阻塞项时，系统会自动关闭该事故；不勾选则保持「已恢复」，由有权限的成员手动关闭。
      </span>
    </section>
  );
}
