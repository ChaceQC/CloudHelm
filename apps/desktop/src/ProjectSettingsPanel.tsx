import { useEffect, useRef, useState } from "react";
import { EnvironmentAuthorizationPanel } from "./EnvironmentAuthorizationPanel";
import { IconCheck, IconCode, IconRefresh, IconSettings } from "./components/Icons";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid } from "./components/Primitives";
import { ProjectDeliveryFields } from "./components/ProjectDeliveryFields";
import { SourceImportSelector } from "./components/SourceImportSelector";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import type { CollaborationMode, Project, ProjectAutomationInput, ProjectAutomationSettings, ProjectAutomationSettingsView } from "./types";
import type { Hub } from "./useHub";
import "./styles/ops-settings.css";

const BUDGET_PRESETS = ["5", "10", "20", "50"];
const INCIDENT_BUDGET_PRESETS = ["0", "1", "2", "5"];

const DEFAULT_AUTOMATION: ProjectAutomationSettings = {
  default_budget_amount: "10",
  default_budget_currency: "USD",
  default_collaboration_mode: "single",
  default_human_test: "disabled",
  default_human_test_skip_allowed: false,
  max_auto_continue_rounds: 8,
  max_auto_rework_attempts: 3,
  incident_investigation_budget_amount: "2",
  default_deployment_binding_ids: [],
  delivery_policy: {
    target_branch: null,
    default_resources: null,
    acceptance: "project",
    release: "after_acceptance",
    auto_deploy: false,
    monitoring: "disabled",
    incident_actions: ["investigate"],
    auto_close_resolved_incidents: false,
  },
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

function normalizeAutomation(raw?: ProjectAutomationInput | ProjectAutomationSettings | null): ProjectAutomationSettings {
  const dp = raw?.delivery_policy;
  return {
    ...DEFAULT_AUTOMATION,
    ...(raw ?? {}),
    default_deployment_binding_ids: raw?.default_deployment_binding_ids ?? DEFAULT_AUTOMATION.default_deployment_binding_ids,
    web_allowed_domains: raw?.web_allowed_domains ?? DEFAULT_AUTOMATION.web_allowed_domains,
    delivery_policy: {
      ...DEFAULT_AUTOMATION.delivery_policy,
      ...(dp ?? {}),
      target_branch: dp?.target_branch ?? null,
      default_resources: dp?.default_resources
        ? {
            memory_mib: dp.default_resources.memory_mib ?? 0,
            cpu_millicores: dp.default_resources.cpu_millicores ?? 0,
            disk_bytes: dp.default_resources.disk_bytes ?? 0,
            pids: dp.default_resources.pids ?? 0,
            heavy_slots: dp.default_resources.heavy_slots ?? 0,
            preview_slots: dp.default_resources.preview_slots ?? 0,
          }
        : null,
      incident_actions: dp?.incident_actions ?? DEFAULT_AUTOMATION.delivery_policy.incident_actions,
    },
  };
}

export function ProjectSettingsPanel({
  hub,
  section = "all",
}: {
  hub: Hub;
  section?: "all" | "general" | "source";
}) {
  const project = hub.project;
  const projectId = project?.project_id ?? "";

  const [projectName, setProjectName] = useState<string>(() => project?.name ?? "");
  const [nameDirty, setNameDirty] = useState(false);
  const [automationDirty, setAutomationDirty] = useState(false);
  const nameDirtyRef = useRef(false);
  const formDirtyRef = useRef(false);
  const [form, setForm] = useState<ProjectAutomationSettings>(() => normalizeAutomation(project?.automation));
  const [webDomainsText, setWebDomainsText] = useState<string>(
    () => (project?.automation?.web_allowed_domains ?? []).join("\n"),
  );
  const [projectRev, setProjectRev] = useState<number>(() => project?.revision ?? 1);
  const [savedMessage, setSavedMessage] = useState("");
  const [partialNotice, setPartialNotice] = useState("");
  const [sourcePreviewId, setSourcePreviewId] = useState("");

  const renameAction = useCommandAction(hub);
  const saveAction = useCommandAction(hub);

  const settingsQuery = useScopedQuery<ProjectAutomationSettingsView>({
    hub,
    route: projectId ? `/api/projects/${encodeURIComponent(projectId)}/automation-settings` : undefined,
    enabled: Boolean(projectId && section !== "source"),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0automation`,
    deps: [hub.domainRevs.project],
  });

  const loading = settingsQuery.loading || settingsQuery.refreshing;

  useEffect(() => {
    nameDirtyRef.current = false;
    setNameDirty(false);
    formDirtyRef.current = false;
    setAutomationDirty(false);
    setProjectName(project?.name ?? "");
    setProjectRev(project?.revision ?? 1);
    setSavedMessage("");
    setPartialNotice("");
    renameAction.clearError();
    saveAction.clearError();
  }, [projectId]);

  useEffect(() => {
    if (!settingsQuery.data) return;
    setProjectRev(prev => Math.max(prev, settingsQuery.data!.project_revision));
    if (!formDirtyRef.current) {
      const merged = normalizeAutomation(settingsQuery.data.automation);
      setForm(merged);
      setWebDomainsText((merged.web_allowed_domains ?? []).join("\n"));
    }
  }, [settingsQuery.data]);

  useEffect(() => {
    if (!project) return;
    if (!nameDirtyRef.current) {
      setProjectName(project.name);
    }
  }, [projectId, project?.name]);

  useEffect(() => {
    if (!project) return;
    setProjectRev(prev => Math.max(prev, project.revision));
  }, [projectId, project?.revision]);

  const markAutomationDirty = () => {
    formDirtyRef.current = true;
    setAutomationDirty(true);
    setSavedMessage("");
    setPartialNotice("");
    saveAction.clearError();
  };

  const reloadSettingsFromServer = () => {
    nameDirtyRef.current = false;
    setNameDirty(false);
    formDirtyRef.current = false;
    setAutomationDirty(false);
    if (project) setProjectName(project.name);
    setSavedMessage("");
    setPartialNotice("");
    renameAction.clearError();
    saveAction.clearError();
    settingsQuery.reload();
  };

  if (!project) return null;

  const renameLockKey = `project:${projectId}:rename`;
  const saveLockKey = `project:${projectId}:automation`;
  const renaming = renameAction.isRunning(renameLockKey) || hub.isBusy(renameLockKey);
  const savingAutomation = saveAction.isRunning(saveLockKey) || hub.isBusy(saveLockKey);
  const savingAll = renaming || savingAutomation;
  const canManage = hub.can("project.manage");
  const currentRevision = Math.max(project.revision, projectRev);

  const trimmedName = projectName.trim();
  const hasNameChange = trimmedName !== project.name;
  const hasAnyChange = hasNameChange || automationDirty;
  const saveAllDisabledReason = hub.whyCannot("project.manage", renaming ? renameLockKey : saveLockKey)
    ?? (hasNameChange && !trimmedName ? "项目名称不能为空" : undefined)
    ?? (!hasAnyChange ? "当前没有未保存的修改" : undefined);

  const currencySymbol = form.default_budget_currency === "CNY" ? "¥" : "$";
  const humanTestMode = form.default_human_test ?? "disabled";

  const handleSaveAll = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canManage || savingAll || !hasAnyChange) return;
    if (hasNameChange && !trimmedName) return;

    setSavedMessage("");
    setPartialNotice("");
    renameAction.clearError();
    saveAction.clearError();

    let workingRevision = currentRevision;
    let savedName = false;
    let savedAutomation = false;

    if (hasNameChange) {
      const renameOutcome = await renameAction.run(
        `/api/projects/${encodeURIComponent(projectId)}`,
        { expected_project_revision: workingRevision, name: trimmedName },
        "PATCH",
        { lockKey: renameLockKey, actionKey: renameLockKey },
      );
      if (!renameOutcome.ok || !renameOutcome.receipt) return;
      const renamed = renameOutcome.receipt.result.project as Project;
      savedName = true;
      nameDirtyRef.current = false;
      setNameDirty(false);
      setProjectName(renamed.name);
      workingRevision = renamed.revision;
      setProjectRev(prev => Math.max(prev, workingRevision));
    }

    if (automationDirty) {
      const parsedDomains = parseDomainList(webDomainsText);
      const nextHumanTest = form.default_human_test ?? "disabled";
      const automationOutcome = await saveAction.run(
        `/api/projects/${encodeURIComponent(projectId)}/automation-settings`,
        {
          expected_project_revision: workingRevision,
          automation: {
            ...form,
            delivery_policy: {
              ...form.delivery_policy,
              target_branch: form.delivery_policy.target_branch?.trim() || null,
            },
            default_budget_amount: form.default_budget_amount.trim(),
            incident_investigation_budget_amount: form.incident_investigation_budget_amount.trim(),
            default_human_test: nextHumanTest,
            default_human_test_skip_allowed: nextHumanTest === "required"
              ? Boolean(form.default_human_test_skip_allowed)
              : false,
            max_auto_continue_rounds: Number(form.max_auto_continue_rounds),
            max_auto_rework_attempts: Number(form.max_auto_rework_attempts),
            web_access_enabled: Boolean(form.web_access_enabled),
            web_allowed_domains: parsedDomains,
          },
        },
        "POST",
        { lockKey: saveLockKey, actionKey: saveLockKey },
      );
      if (!automationOutcome.ok || !automationOutcome.receipt) {
        if (savedName) {
          setPartialNotice("项目名称已保存，但自动化设置提交失败，请查看错误并重试。");
          settingsQuery.reload();
        }
        return;
      }
      savedAutomation = true;
      formDirtyRef.current = false;
      setAutomationDirty(false);
      const saved = automationOutcome.receipt.result.project as Project;
      settingsQuery.setData({
        project_id: saved.project_id,
        project_revision: saved.revision,
        automation: normalizeAutomation(saved.automation),
      });
    }

    if (savedName && savedAutomation) {
      setSavedMessage("项目名称与自动化设置已全部保存，新策略将应用于后续任务和发布。");
    } else if (savedName) {
      setSavedMessage("项目名称已保存。");
    } else if (savedAutomation) {
      setSavedMessage("自动化设置已保存，将应用于后续任务和发布。");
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

  const changedParts: string[] = [];
  if (hasNameChange) changedParts.push("项目名称");
  if (automationDirty) changedParts.push("自动化设置");

  return (
    <div className="ch-single-pane">
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div>
          <h1 className="ch-list-title" style={{ fontSize: 16 }}>
            <IconSettings size={16} />
            <span>项目基本信息与自动化 · {project.name}</span>
          </h1>
          <p className="ch-muted" style={{ margin: "2px 0 0" }}>
            设置新需求的开发方式、预算和交付目标。环境预授权在下方单独管理。
          </p>
        </div>
        <button type="button" className="ch-btn ch-btn-sm" disabled={loading || savingAll} onClick={reloadSettingsFromServer}>
          <IconRefresh size={12} />
          <span>{loading ? "读取中…" : "重新读取"}</span>
        </button>
      </div>

      {!hub.availableActions.includes("project.manage") && (
        <Callout tone="info">修改项目名称和交付设置需要项目管理权限。</Callout>
      )}

      {savedMessage && <Callout tone="success">{savedMessage}</Callout>}
      {partialNotice && <Callout tone="warn">{partialNotice}</Callout>}
      {settingsQuery.error && <ErrorNotice code={settingsQuery.error} prefix="读取自动化设置失败" />}
      {settingsQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={settingsQuery.refreshError}
          prefix="后台刷新自动化设置失败（仍显示当前内容）"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadSettingsFromServer}>重试</button>}
        />
      )}
      {renameAction.error && <ErrorNotice code={renameAction.error} prefix="保存项目名称失败" />}
      {saveAction.error && <ErrorNotice code={saveAction.error} prefix="保存自动化设置失败" />}

      <form className="ch-settings-cards" onSubmit={e => void handleSaveAll(e)}>
        {/* Card 1: Basic Info */}
        <section className="ch-card">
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
            <span className="ch-field-label">
              项目名称（1～160 字）{nameDirty && hasNameChange ? " · 未保存" : ""}
            </span>
            <input
              className="ch-input"
              disabled={!canManage || savingAll}
              value={projectName}
              maxLength={160}
              required
              onChange={e => {
                nameDirtyRef.current = true;
                setNameDirty(true);
                setProjectName(e.target.value);
                setSavedMessage("");
                setPartialNotice("");
                renameAction.clearError();
              }}
              placeholder="输入项目名称"
            />
          </label>
        </section>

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
                  disabled={!canManage || savingAll}
                  className={`ch-choice-card ${form.default_collaboration_mode === mode ? "selected skip" : ""}`}
                  onClick={() => {
                    markAutomationDirty();
                    setForm(prev => ({ ...prev, default_collaboration_mode: mode }));
                  }}
                >
                  <strong>{title}</strong>
                  <span className="ch-muted" style={{ fontSize: 12 }}>{desc}</span>
                </button>
              ))}
            </div>
          </div>

          <div className="ch-field">
            <span className="ch-field-label">默认人工测试策略</span>
            <div className="ch-collab-choices">
              {([
                ["disabled", "无需人工测试", "通过自动验收与审查后即可完成任务"],
                ["required", "必须人工测试", "自动验收后需测试人员核验确认再完成"],
              ] as const).map(([mode, title, desc]) => (
                <button
                  key={mode}
                  type="button"
                  disabled={!canManage || savingAll}
                  className={`ch-choice-card ${humanTestMode === mode ? "selected skip" : ""}`}
                  onClick={() => {
                    markAutomationDirty();
                    setForm(prev => ({
                      ...prev,
                      default_human_test: mode,
                      default_human_test_skip_allowed: mode === "required"
                        ? Boolean(prev.default_human_test_skip_allowed)
                        : false,
                    }));
                  }}
                >
                  <strong>{title}</strong>
                  <span className="ch-muted" style={{ fontSize: 12 }}>{desc}</span>
                </button>
              ))}
            </div>
            {humanTestMode === "required" && (
              <label className="ch-check" style={{ marginTop: 6 }}>
                <input
                  type="checkbox"
                  disabled={!canManage || savingAll}
                  checked={Boolean(form.default_human_test_skip_allowed)}
                  onChange={e => {
                    markAutomationDirty();
                    setForm(prev => ({ ...prev, default_human_test_skip_allowed: e.target.checked }));
                  }}
                />
                <span>允许有权限的测试人员在必要时跳过人工测试</span>
              </label>
            )}
          </div>

          <div className="ch-form-row">
            <div className="ch-field">
              <span className="ch-field-label">
                <span>每个任务的模型预算上限（{form.default_budget_currency}）</span>
                <span className="ch-preset-row">
                  {BUDGET_PRESETS.map(val => (
                    <button
                      key={val}
                      type="button"
                      disabled={!canManage || savingAll}
                      className={`ch-preset-btn ${form.default_budget_amount === val ? "active" : ""}`}
                      onClick={() => {
                        markAutomationDirty();
                        setForm(prev => ({ ...prev, default_budget_amount: val }));
                      }}
                    >
                      {currencySymbol}{val}
                    </button>
                  ))}
                </span>
              </span>
              <input
                className="ch-input ch-input-mono"
                disabled={!canManage || savingAll}
                value={form.default_budget_amount}
                onChange={e => {
                  markAutomationDirty();
                  setForm(prev => ({ ...prev, default_budget_amount: e.target.value }));
                }}
                required
                inputMode="decimal"
                pattern="(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?"
              />
            </div>

            <label className="ch-field">
              <span className="ch-field-label">默认币种</span>
              <select
                className="ch-select"
                disabled={!canManage || savingAll}
                value={form.default_budget_currency}
                onChange={e => {
                  markAutomationDirty();
                  setForm(prev => ({ ...prev, default_budget_currency: e.target.value as "USD" | "CNY" }));
                }}
              >
                <option value="USD">USD（美元 $）</option>
                <option value="CNY">CNY（人民币 ¥）</option>
              </select>
            </label>
          </div>
        </section>

        {/* Card 3: Auto-advance Limits */}
        <section className="ch-card">
          <h2 className="ch-section-title">自动推进上限</h2>
          <label className="ch-field">
            <span className="ch-field-label">每个会话自动继续的轮数（0～32 轮）</span>
            <input
              className="ch-input ch-input-mono"
              style={{ maxWidth: 260 }}
              type="number"
              min={0}
              max={32}
              disabled={!canManage || savingAll}
              value={form.max_auto_continue_rounds}
              onChange={e => {
                markAutomationDirty();
                setForm(prev => ({ ...prev, max_auto_continue_rounds: Number(e.target.value) }));
              }}
              required
            />
            <span className="ch-field-hint">设为 0 时由你手动继续。收到工具结果或同事回复后继续，不占轮数。</span>
          </label>
          <label className="ch-field">
            <span className="ch-field-label">自动返工次数上限（0～16 次）</span>
            <input
              className="ch-input ch-input-mono"
              style={{ maxWidth: 260 }}
              type="number"
              min={0}
              max={16}
              disabled={!canManage || savingAll}
              value={form.max_auto_rework_attempts}
              onChange={e => {
                markAutomationDirty();
                setForm(prev => ({ ...prev, max_auto_rework_attempts: Number(e.target.value) }));
              }}
              required
            />
            <span className="ch-field-hint">验收失败或合并冲突时，最多自动修复几次。</span>
          </label>

          <div className="ch-field">
            <span className="ch-field-label">
              <span>故障自动调查预算（{form.default_budget_currency}，填 0 关闭）</span>
              <span className="ch-preset-row">
                {INCIDENT_BUDGET_PRESETS.map(val => (
                  <button
                    key={val}
                    type="button"
                    disabled={!canManage || savingAll}
                    className={`ch-preset-btn ${form.incident_investigation_budget_amount === val ? "active" : ""}`}
                    onClick={() => {
                      markAutomationDirty();
                      setForm(prev => ({ ...prev, incident_investigation_budget_amount: val }));
                    }}
                  >
                    {val === "0" ? "关闭 (0)" : `${currencySymbol}${val}`}
                  </button>
                ))}
              </span>
            </span>
            <input
              className="ch-input ch-input-mono"
              style={{ maxWidth: 260 }}
              disabled={!canManage || savingAll}
              value={form.incident_investigation_budget_amount}
              onChange={e => {
                markAutomationDirty();
                setForm(prev => ({ ...prev, incident_investigation_budget_amount: e.target.value }));
              }}
              required
              inputMode="decimal"
              pattern="(0|[1-9][0-9]{0,15})(\.[0-9]{1,8})?"
            />
            <span className="ch-field-hint">触发故障时自动启动运维 Agent 做只读诊断的预算上限。</span>
          </div>
        </section>

        <ProjectDeliveryFields
          hub={hub}
          settings={form}
          disabled={!canManage || savingAll}
          onChange={patch => {
            markAutomationDirty();
            setForm(prev => ({ ...prev, ...patch }));
          }}
        />

        {/* Card 5: Agent Web Access */}
        <section className="ch-card">
          <h2 className="ch-section-title">Agent 联网查阅</h2>
          <label className="ch-check">
            <input
              type="checkbox"
              disabled={!canManage || savingAll}
              checked={form.web_access_enabled}
              onChange={e => {
                markAutomationDirty();
                setForm(prev => ({ ...prev, web_access_enabled: e.target.checked }));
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
              disabled={!canManage || savingAll || !form.web_access_enabled}
              value={webDomainsText}
              onChange={e => {
                markAutomationDirty();
                setWebDomainsText(e.target.value);
              }}
              placeholder={"docs.python.org\nfastapi.tiangolo.com"}
            />
            <span className="ch-field-hint">
              留空表示不限制公开域名；填写后仅允许访问所列域名及其子域名。
            </span>
          </label>
        </section>

        <div className="ch-settings-save-bar">
          <span className="ch-save-status">
            {changedParts.length > 0 ? (
              <span style={{ color: "var(--warn-fg)", fontWeight: 500 }}>
                有未保存修改（{changedParts.join("、")}），点击右侧按钮一并保存
              </span>
            ) : (
              <span className="ch-muted">此处保存项目名称与自动化设置，环境预授权单独保存。</span>
            )}
          </span>
          <ActionButton
            type="submit"
            variant="primary"
            disabled={!canManage || savingAll || Boolean(saveAllDisabledReason)}
            disabledReason={saveAllDisabledReason}
          >
            <IconCheck size={13} />
            <span>{savingAll ? "正在保存…" : "保存项目设置"}</span>
          </ActionButton>
        </div>
      </form>

      <EnvironmentAuthorizationPanel hub={hub} />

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
