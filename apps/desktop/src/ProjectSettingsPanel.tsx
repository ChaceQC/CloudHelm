import { useEffect, useMemo, useState } from "react";
import { codeOf, sessionChanged } from "./api";
import { IconCheck, IconRefresh, IconSettings } from "./components/Icons";
import { ActionButton, Callout, ErrorNotice } from "./components/Primitives";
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
};

export function ProjectSettingsPanel({ hub }: { hub: Hub }) {
  const snapshot = hub.snapshot;
  const project = snapshot?.project;
  const projectId = project?.project_id ?? "";

  const environments = useMemo(
    () => (snapshot?.objects ?? []).filter(o => o.kind === "environment"),
    [snapshot?.objects],
  );

  const [form, setForm] = useState<ProjectAutomationSettings>(() => project?.automation ?? DEFAULT_AUTOMATION);
  const [projectRev, setProjectRev] = useState<number>(() => project?.revision ?? 1);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [savedNotice, setSavedNotice] = useState(false);
  const [error, setError] = useState("");
  const [sourcePreviewId, setSourcePreviewId] = useState("");

  const loadSettings = () => {
    if (!projectId || !hub.generation) return;
    setLoading(true);
    setError("");
    void hub.query<ProjectAutomationSettingsView>(
      `/api/projects/${encodeURIComponent(projectId)}/automation-settings`,
    ).then(
      data => {
        setForm(data.automation);
        setProjectRev(data.project_revision);
      },
      reason => { if (!sessionChanged(reason)) setError(codeOf(reason)); },
    ).finally(() => setLoading(false));
  };

  useEffect(() => {
    setSavedNotice(false);
    loadSettings();
  }, [projectId, hub.generation]);

  if (!project) return null;

  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");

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

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>
            <IconSettings size={16} />
            <span>项目自动化设置 · {project.name}</span>
          </h1>
          <p className="ch-muted" style={{ margin: "2px 0 0" }}>
            配置新需求的默认预算、协作模式、自动续跑/返工上限、故障自动调查额度以及默认准备上线的目标环境。
          </p>
        </div>
        <button type="button" className="ch-btn ch-btn-sm" disabled={loading} onClick={loadSettings}>
          <IconRefresh size={12} />
          <span>{loading ? "读取中…" : "重新读取"}</span>
        </button>
      </div>

      {!hub.snapshot?.available_actions.includes("project.manage") && (
        <Callout tone="info">当前账号只能查看设置，修改项目自动化配置需要项目管理权限。</Callout>
      )}

      {savedNotice && (
        <Callout tone="success" title="项目自动化设置已保存">
          新提交的需求、自动返工、发布准备与线上故障调查都会按最新配置生效。
        </Callout>
      )}

      {error && <ErrorNotice code={error} prefix="项目设置操作失败" />}

      <form className="ch-card" onSubmit={handleSave}>
        <div className="ch-field">
          <span className="ch-field-label">默认协作方式</span>
          <div className="ch-collab-choices">
            {([
              ["single", "单开发自动", "新建需求默认直接用默认模型开工"],
              ["multi", "多 Agent 自动协作", "新建需求默认先协调拆分，再并行开发和自动组合"],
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
            <span className="ch-field-hint">单个工作项未交出候选前，最多连续自动跑几轮；设为 0 表示只跑首轮。</span>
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
            <span className="ch-field-hint">遇到正式验收失败或合并冲突时，最多自动唤醒开发修复几次。</span>
          </label>
        </div>

        <div className="ch-field">
          <span className="ch-field-label">
            <span>故障自动只读调查预算（{form.default_budget_currency}，填 0 关闭自动调查）</span>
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
          <span className="ch-field-hint">线上触发故障时，自动拉起运维 Agent 做只读诊断与建议的预算上限（不会自主执行重启或上线）。</span>
        </div>

        <div className="ch-field">
          <span className="ch-field-label">自动准备部署的目标环境</span>
          {environments.length === 0 ? (
            <span className="ch-muted">当前项目还没有绑定环境；绑定后新版本会自动为所有在线环境备好待批准部署计划。</span>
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
              <span className="ch-field-hint">
                全部不勾选时，新版本默认覆盖项目下所有已绑定且节点在线的环境。
              </span>
            </div>
          )}
        </div>

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={!canManage || saving}
            disabledReason={manageDisabledReason}
          >
            <IconCheck size={13} />
            <span>{saving ? "正在保存…" : "保存自动化设置"}</span>
          </ActionButton>
        </div>
      </form>

      <section className="ch-card">
        <div className="ch-section-head">
          <h2 className="ch-section-title">项目默认代码来源</h2>
          <span className="ch-muted">新需求未手动指定源码时，会自动选用最新已登记的有效源码</span>
        </div>
        <SourceImportSelector
          hub={hub}
          projectId={project.project_id}
          projectRevision={project.revision}
          sourceId={sourcePreviewId}
          onChangeSourceId={setSourcePreviewId}
        />
      </section>
    </div>
  );
}
