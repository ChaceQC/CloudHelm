import { useEffect, useMemo, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { IconCheck, IconCode, IconRefresh, IconSettings } from "./components/Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid } from "./components/Primitives";
import { SourceImportSelector } from "./components/SourceImportSelector";
import { shortenId } from "./lib/format";
import type { CollaborationMode, ProjectAutomationSettings, ProjectAutomationSettingsView } from "./types";
import type { Hub } from "./useHub";

const BUDGET_PRESETS = ["5", "10", "20", "50"];
const INCIDENT_BUDGET_PRESETS = ["0", "1", "2", "5"];

const DEFAULT_AUTOMATION: ProjectAutomationSettings = {
  default_budget_amount: "10",
  default_budget_currency: "USD",
  default_collaboration_mode: "single",
  max_auto_continue_rounds: 8,
  max_auto_rework_attempts: 3,
  incident_investigation_budget_amount: "2",
  default_deployment_binding_ids: [],
  web_access_enabled: false,
  web_allowed_domains: [],
};

function parseDomainList(raw: string): string[] {
  const seen = new Set<string>();
  const result: string[] = [];
  for (const piece of raw.split(/[\s,，;；]+/)) {
    const item = piece.trim().toLowerCase().replace(/^\*\./, "").replace(/^\.+|\.+$/g, "");
    if (!item || seen.has(item)) continue;
    seen.add(item);
    result.push(item);
  }
  return result;
}

export function ProjectSettingsPanel({
  hub,
  section = "all",
}: {
  hub: Hub;
  section?: "all" | "general" | "source";
}) {
  const snapshot = hub.snapshot;
  const project = snapshot?.project;
  const projectId = project?.project_id ?? "";

  const environments = useMemo(
    () => (snapshot?.objects ?? []).filter(o => o.kind === "environment"),
    [snapshot?.objects],
  );

  const [projectName, setProjectName] = useState<string>(() => project?.name ?? "");
  const [renaming, setRenaming] = useState(false);
  const [renameSaved, setRenameSaved] = useState(false);
  const [renameError, setRenameError] = useState("");
  const [form, setForm] = useState<ProjectAutomationSettings>(() => ({
    ...DEFAULT_AUTOMATION,
    ...(project?.automation ?? {}),
  }));
  const [webDomainsText, setWebDomainsText] = useState<string>(
    () => (project?.automation?.web_allowed_domains ?? []).join("\n"),
  );
  const [projectRev, setProjectRev] = useState<number>(() => project?.revision ?? 1);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const [error, setError] = useState("");
  const [sourcePreviewId, setSourcePreviewId] = useState("");

  const loadSettings = () => {
    if (!projectId || !hub.generation || section === "source") return;
    setLoading(true);
    setError("");
    void hub.query<ProjectAutomationSettingsView>(
      `/api/projects/${encodeURIComponent(projectId)}/automation-settings`,
    ).then(
      data => {
        const merged = { ...DEFAULT_AUTOMATION, ...data.automation };
        setForm(merged);
        setWebDomainsText((merged.web_allowed_domains ?? []).join("\n"));
        setProjectRev(data.project_revision);
      },
      reason => { if (!sessionChanged(reason)) setError(codeOf(reason)); },
    ).finally(() => setLoading(false));
  };

  useEffect(() => {
    setSavedNotice(false);
    setRenameSaved(false);
    setRenameError("");
    loadSettings();
  }, [projectId, hub.generation, section]);

  useEffect(() => {
    if (project) {
      setProjectName(project.name);
      setProjectRev(prev => Math.max(prev, project.revision));
    }
  }, [projectId, project?.name, project?.revision]);

  if (!project) return null;

  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");
  const currentRevision = Math.max(project.revision, projectRev);
  const trimmedName = projectName.trim();
  const canSubmitRename = canManage && !renaming && trimmedName.length > 0 && trimmedName !== project.name;

  const handleRename = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canSubmitRename) return;
    setRenameError("");
    setRenameSaved(false);
    setRenaming(true);
    const outcome = await hub.command(
      `/api/projects/${encodeURIComponent(projectId)}`,
      { expected_project_revision: currentRevision, name: trimmedName },
      "PATCH",
    );
    setRenaming(false);
    if (outcome.ok) {
      setRenameSaved(true);
      loadSettings();
    } else if (outcome.error) {
      setRenameError(outcome.error);
    }
  };

  const toggleBinding = (bindingId: string) => {
    setForm(prev => {
      const has = prev.default_deployment_binding_ids.includes(bindingId);
      const next = has
        ? prev.default_deployment_binding_ids.filter(id => id !== bindingId)
        : [...prev.default_deployment_binding_ids, bindingId];
      return { ...prev, default_deployment_binding_ids: next };
    });
    setSavedNotice(false);
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canManage) return;
    setError("");
    setSavedNotice(false);
    setSaving(true);
    const parsedDomains = parseDomainList(webDomainsText);
    const outcome = await hub.command(
      `/api/projects/${encodeURIComponent(projectId)}/automation-settings`,
      {
        expected_project_revision: Math.max(project.revision, projectRev),
        automation: {
          ...form,
          default_budget_amount: form.default_budget_amount.trim(),
          incident_investigation_budget_amount: form.incident_investigation_budget_amount.trim(),
          max_auto_continue_rounds: Number(form.max_auto_continue_rounds),
          max_auto_rework_attempts: Number(form.max_auto_rework_attempts),
          web_access_enabled: Boolean(form.web_access_enabled),
          web_allowed_domains: parsedDomains,
        },
      },
    );
    setSaving(false);
    if (outcome.ok) {
      setSavedNotice(true);
      loadSettings();
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  if (section === "source") {
    return (
      <div className="ch-single-pane">
        <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
          <div>
            <h1 className="ch-list-title" style={{ fontSize: 16 }}>
              <IconCode size={16} />
              <span>默认代码来源 · {project.name}</span>
            </h1>
            <p className="ch-muted" style={{ margin: "2px 0 0" }}>
              管理项目默认源码仓库，并检查构建和部署要求。
            </p>
          </div>
        </div>
        <section className="ch-card">
          <SourceImportSelector
            hub={hub}
            projectId={project.project_id}
            projectRevision={currentRevision}
            sourceId={sourcePreviewId}
            onChangeSourceId={setSourcePreviewId}
          />
        </section>
      </div>
    );
  }

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>
            <IconSettings size={16} />
            <span>项目基本信息与自动化 · {project.name}</span>
          </h1>
          <p className="ch-muted" style={{ margin: "2px 0 0" }}>
            配置项目名称、默认研发策略、自动推进上限和默认发布环境。
          </p>
        </div>
        <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={loadSettings}>
          <IconRefresh size={12} />
          <span>{loading ? "读取中…" : "重新读取"}</span>
        </button>
      </div>

      {!hub.snapshot?.available_actions.includes("project.manage") && (
        <Callout tone="info">当前账号只有查看权限，修改设置需要项目管理权限。</Callout>
      )}

      {/* Card 1: Basic Info */}
      <form className="ch-card" onSubmit={e => void handleRename(e)}>
        <div className="ch-section-head">
          <h2 className="ch-section-title">基本信息</h2>
          <span className="ch-muted ch-mono" style={{ fontSize: 12 }}>修订 r{currentRevision}</span>
        </div>
        <KeyValueGrid
          items={[
            { label: "项目 ID", value: <IdChip value={project.project_id} /> },
            { label: "所有者", value: <IdChip value={project.owner_user_id} /> },
            { label: "权限修订", value: <span className="ch-mono">r{project.permission_revision}</span> },
            { label: "策略修订", value: <span className="ch-mono">r{project.policy_revision}</span> },
          ]}
        />
        <label className="ch-field">
          <span className="ch-field-label">项目名称（1～160 字）</span>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <input
              className="ch-input"
              style={{ flex: 1, minWidth: 220 }}
              disabled={!canManage || renaming}
              value={projectName}
              maxLength={160}
              required
              onChange={e => { setProjectName(e.target.value); setRenameSaved(false); setRenameError(""); }}
              placeholder="输入项目名称"
            />
            <ActionButton
              type="submit"
              variant="primary"
              disabled={!canSubmitRename}
              disabledReason={manageDisabledReason ?? (!trimmedName ? "名称不能为空" : trimmedName === project.name ? "名称未修改" : undefined)}
            >
              <IconCheck size={13} />
              <span>{renaming ? "保存中…" : "保存名称"}</span>
            </ActionButton>
          </div>
        </label>
        {renameSaved && <Callout tone="success">项目名称已更新。</Callout>}
        {renameError && <ErrorNotice code={renameError} prefix="重命名失败" />}
      </form>

      {savedNotice && <Callout tone="success">自动化设置已保存，将应用于后续任务和发布。</Callout>}
      {error && <ErrorNotice code={error} prefix="保存设置失败" />}

      <form className="ch-settings-cards" onSubmit={e => void handleSave(e)}>
        {/* Card 2: Default Dev Strategy */}
        <section className="ch-card">
          <h2 className="ch-section-title">研发默认策略</h2>
          <div className="ch-field">
            <span className="ch-field-label">默认协作模式</span>
            <div className="ch-collab-choices">
              {([
                ["single", "单开发自动", "新建需求直接用默认模型开工"],
                ["multi", "多 Agent 协作", "先拆分子项，并行开发后组合验收"],
              ] as [CollaborationMode, string, string][]).map(([mode, title, desc]) => (
                <button
                  key={mode}
                  type="button"
                  disabled={!canManage}
                  className={`ch-choice-card ${form.default_collaboration_mode === mode ? "selected skip" : ""}`}
                  onClick={() => { setForm(prev => ({ ...prev, default_collaboration_mode: mode })); setSavedNotice(false); }}
                >
                  <strong>{title}</strong>
                  <span className="ch-muted" style={{ fontSize: 11 }}>{desc}</span>
                </button>
              ))}
            </div>
          </div>

          <div className="ch-form-row">
            <div className="ch-field">
              <span className="ch-field-label">
                <span>默认任务预算上限</span>
                <span className="ch-preset-row">
                  {BUDGET_PRESETS.map(val => (
                    <button
                      key={val}
                      type="button"
                      disabled={!canManage}
                      className={`ch-preset-btn ${form.default_budget_amount === val ? "active" : ""}`}
                      onClick={() => { setForm(prev => ({ ...prev, default_budget_amount: val })); setSavedNotice(false); }}
                    >
                      {val}
                    </button>
                  ))}
                </span>
              </span>
              <input
                className="ch-input ch-input-mono"
                disabled={!canManage}
                value={form.default_budget_amount}
                onChange={e => { setForm(prev => ({ ...prev, default_budget_amount: e.target.value })); setSavedNotice(false); }}
                required
                inputMode="decimal"
                pattern="(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?"
              />
            </div>

            <label className="ch-field">
              <span className="ch-field-label">默认币种</span>
              <select
                className="ch-select"
                disabled={!canManage}
                value={form.default_budget_currency}
                onChange={e => { setForm(prev => ({ ...prev, default_budget_currency: e.target.value as "USD" | "CNY" })); setSavedNotice(false); }}
              >
                <option value="USD">USD（美元）</option>
                <option value="CNY">CNY（人民币）</option>
              </select>
            </label>
          </div>
        </section>

        {/* Card 3: Auto-advance Limits */}
        <section className="ch-card">
          <h2 className="ch-section-title">自动推进上限</h2>
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">自动续跑轮次上限（0～32 轮）</span>
              <input
                className="ch-input ch-input-mono"
                type="number"
                min={0}
                max={32}
                disabled={!canManage}
                value={form.max_auto_continue_rounds}
                onChange={e => { setForm(prev => ({ ...prev, max_auto_continue_rounds: Number(e.target.value) })); setSavedNotice(false); }}
                required
              />
              <span className="ch-field-hint">保留字段（当前已取消自动续跑/对话轮次限制，任务将持续推进直至完成、达到预算或需人工决策）。</span>
            </label>

            <label className="ch-field">
              <span className="ch-field-label">自动返工次数上限（0～16 次）</span>
              <input
                className="ch-input ch-input-mono"
                type="number"
                min={0}
                max={16}
                disabled={!canManage}
                value={form.max_auto_rework_attempts}
                onChange={e => { setForm(prev => ({ ...prev, max_auto_rework_attempts: Number(e.target.value) })); setSavedNotice(false); }}
                required
              />
              <span className="ch-field-hint">验收失败或合并冲突时，最多自动修复几次。</span>
            </label>
          </div>

          <div className="ch-field">
            <span className="ch-field-label">
              <span>故障自动调查预算（{form.default_budget_currency}，填 0 关闭）</span>
              <span className="ch-preset-row">
                {INCIDENT_BUDGET_PRESETS.map(val => (
                  <button
                    key={val}
                    type="button"
                    disabled={!canManage}
                    className={`ch-preset-btn ${form.incident_investigation_budget_amount === val ? "active" : ""}`}
                    onClick={() => { setForm(prev => ({ ...prev, incident_investigation_budget_amount: val })); setSavedNotice(false); }}
                  >
                    {val === "0" ? "关闭 (0)" : val}
                  </button>
                ))}
              </span>
            </span>
            <input
              className="ch-input ch-input-mono"
              style={{ maxWidth: 260 }}
              disabled={!canManage}
              value={form.incident_investigation_budget_amount}
              onChange={e => { setForm(prev => ({ ...prev, incident_investigation_budget_amount: e.target.value })); setSavedNotice(false); }}
              required
              inputMode="decimal"
              pattern="(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?"
            />
            <span className="ch-field-hint">触发故障时自动启动运维 Agent 做只读诊断的预算上限。</span>
          </div>
        </section>

        {/* Card 4: Default Deployment Environments */}
        <section className="ch-card">
          <h2 className="ch-section-title">默认发布环境</h2>
          {environments.length === 0 ? (
            <span className="ch-muted">还没有绑定环境；绑定后新版本会自动为在线环境准备部署计划。</span>
          ) : (
            <div className="ch-form-stack">
              {environments.map(env => {
                const checked = form.default_deployment_binding_ids.includes(env.object_id);
                return (
                  <label className="ch-check" key={env.object_id}>
                    <input
                      type="checkbox"
                      disabled={!canManage}
                      checked={checked}
                      onChange={() => toggleBinding(env.object_id)}
                    />
                    <span>
                      <strong>{env.target_id ?? shortenId(env.object_id)}</strong>
                      <span className="ch-muted" style={{ marginLeft: 6 }}>({shortenId(env.object_id, 12, 4)})</span>
                    </span>
                  </label>
                );
              })}
              <span className="ch-field-hint">不勾选任何项时，默认覆盖所有已绑定且在线的环境。</span>
            </div>
          )}
        </section>

        {/* Card 5: Agent Web Access */}
        <section className="ch-card">
          <h2 className="ch-section-title">Agent 联网查阅</h2>
          <label className="ch-check">
            <input
              type="checkbox"
              disabled={!canManage}
              checked={form.web_access_enabled}
              onChange={e => {
                setForm(prev => ({ ...prev, web_access_enabled: e.target.checked }));
                setSavedNotice(false);
              }}
            />
            <span>
              <strong>允许新建任务联网搜索和读取公开网页</strong>
              <span className="ch-muted" style={{ display: "block", fontSize: 12, marginTop: 2 }}>
                开启后，新建任务的 Agent 可通过 Hub 查阅公开技术文档；开发和构建容器仍保持断网。
              </span>
            </span>
          </label>
          <label className="ch-field" style={{ marginTop: 10 }}>
            <span className="ch-field-label">允许访问的域名（可选，每行一个或用逗号分隔，最多 32 个）</span>
            <textarea
              className="ch-textarea ch-input-mono"
              rows={3}
              disabled={!canManage || !form.web_access_enabled}
              value={webDomainsText}
              onChange={e => {
                setWebDomainsText(e.target.value);
                setSavedNotice(false);
              }}
              placeholder={"docs.python.org\nfastapi.tiangolo.com"}
            />
            <span className="ch-field-hint">
              留空表示不限制公开域名；填写后仅允许访问所列域名及其子域名。
            </span>
          </label>
        </section>

        <div className="ch-settings-save-bar">
          <span className="ch-muted" style={{ fontSize: 12 }}>研发策略、自动上限、联网设置和默认发布环境将一并保存。</span>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={!canManage || saving}
            disabledReason={manageDisabledReason}
          >
            <IconCheck size={13} />
            <span>{saving ? "保存中…" : "保存自动化设置"}</span>
          </ActionButton>
        </div>
      </form>

      {section === "all" && (
        <section className="ch-card">
          <div className="ch-section-head">
            <h2 className="ch-section-title">默认代码来源</h2>
          </div>
          <SourceImportSelector
            hub={hub}
            projectId={project.project_id}
            projectRevision={currentRevision}
            sourceId={sourcePreviewId}
            onChangeSourceId={setSourcePreviewId}
          />
        </section>
      )}
    </div>
  );
}
