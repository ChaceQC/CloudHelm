import { useEffect, useRef, useState } from "react";
import { EnvironmentAuthorizationPanel } from "./EnvironmentAuthorizationPanel";
import { IconCheck, IconCode, IconRefresh, IconSettings } from "./components/Icons";
import { ActionButton, Callout, ErrorNotice, IdChip } from "./components/Primitives";
import { ProjectDeliveryFields } from "./components/ProjectDeliveryFields";
import { SourceImportSelector } from "./components/SourceImportSelector";
import { useCommandAction } from "./lib/useCommandAction";
import { useScopedQuery } from "./lib/useScopedQuery";
import { useUxMode } from "./lib/uxMode";
import type { Project, ProjectAutomationInput, ProjectAutomationSettings, ProjectAutomationSettingsView } from "./types";
import type { Hub } from "./useHub";
import "./styles/ops-settings.css";

const BUDGET_PRESETS = ["5", "10", "20", "50"];
const INCIDENT_BUDGET_PRESETS = ["0", "1", "2", "5"];

const DEFAULT_AUTOMATION: ProjectAutomationSettings = {
  default_budget_amount: "10",
  default_budget_currency: "USD",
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
    default_budget_amount: raw?.default_budget_amount ?? DEFAULT_AUTOMATION.default_budget_amount,
    default_budget_currency: raw?.default_budget_currency ?? DEFAULT_AUTOMATION.default_budget_currency,
    default_human_test: raw?.default_human_test ?? DEFAULT_AUTOMATION.default_human_test,
    default_human_test_skip_allowed: raw?.default_human_test_skip_allowed ?? DEFAULT_AUTOMATION.default_human_test_skip_allowed,
    max_auto_continue_rounds: raw?.max_auto_continue_rounds ?? DEFAULT_AUTOMATION.max_auto_continue_rounds,
    max_auto_rework_attempts: raw?.max_auto_rework_attempts ?? DEFAULT_AUTOMATION.max_auto_rework_attempts,
    incident_investigation_budget_amount: raw?.incident_investigation_budget_amount ?? DEFAULT_AUTOMATION.incident_investigation_budget_amount,
    default_deployment_binding_ids: raw?.default_deployment_binding_ids ?? DEFAULT_AUTOMATION.default_deployment_binding_ids,
    web_access_enabled: raw?.web_access_enabled ?? DEFAULT_AUTOMATION.web_access_enabled,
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
  embedded = false,
}: {
  hub: Hub;
  section?: "all" | "general" | "source";
  embedded?: boolean;
}) {
  const { isExpert } = useUxMode();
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

  const resetUnsavedChanges = () => {
    nameDirtyRef.current = false;
    setNameDirty(false);
    formDirtyRef.current = false;
    setAutomationDirty(false);
    if (project) setProjectName(project.name);
    const baseline = normalizeAutomation(settingsQuery.data?.automation ?? project?.automation);
    setForm(baseline);
    setWebDomainsText((baseline.web_allowed_domains ?? []).join("\n"));
    setSavedMessage("");
    setPartialNotice("");
    renameAction.clearError();
    saveAction.clearError();
  };

  const reloadSettingsFromServer = () => {
    resetUnsavedChanges();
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
      const nextAutomation: ProjectAutomationSettings = {
        default_budget_amount: form.default_budget_amount.trim(),
        default_budget_currency: form.default_budget_currency,
        max_auto_continue_rounds: Number(form.max_auto_continue_rounds),
        max_auto_rework_attempts: Number(form.max_auto_rework_attempts),
        incident_investigation_budget_amount: form.incident_investigation_budget_amount.trim(),
        default_deployment_binding_ids: form.default_deployment_binding_ids,
        delivery_policy: {
          ...form.delivery_policy,
          target_branch: form.delivery_policy.target_branch?.trim() || null,
        },
        web_access_enabled: Boolean(form.web_access_enabled),
        web_allowed_domains: parsedDomains,
        default_human_test: nextHumanTest,
        default_human_test_skip_allowed: nextHumanTest === "required"
          ? Boolean(form.default_human_test_skip_allowed)
          : false,
      };
      const automationOutcome = await saveAction.run(
        `/api/projects/${encodeURIComponent(projectId)}/automation-settings`,
        {
          expected_project_revision: workingRevision,
          automation: nextAutomation,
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
      setSavedMessage("项目设置已保存。");
    } else if (savedName) {
      setSavedMessage("项目名称已保存。");
    } else if (savedAutomation) {
      setSavedMessage("自动化设置已保存。");
    }
  };

  if (section === "source") {
    return (
      <div className={embedded ? "ch-settings-group" : "ch-single-pane"}>
        <header className="ch-settings-page-head">
          <h1 className="ch-settings-page-title">
            <IconCode size={16} />
            <span>代码仓库</span>
          </h1>
        </header>
        <section className="ch-settings-group-card ch-settings-card-padded">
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
  if (automationDirty) changedParts.push("自动化策略");

  return (
    <div className="ch-single-pane">
      <header className="ch-settings-page-head">
        <h1 className="ch-settings-page-title">
          <IconSettings size={16} />
          <span>基本与自动化</span>
        </h1>
        <button type="button" className="ch-btn ch-btn-sm ch-btn-ghost" disabled={loading || savingAll} onClick={reloadSettingsFromServer}>
          <IconRefresh size={12} />
          <span>{loading ? "读取中…" : "重新读取"}</span>
        </button>
      </header>

      {!hub.availableActions.includes("project.manage") && (
        <Callout tone="info">当前账号仅可查看设置，修改需要项目管理权限。</Callout>
      )}

      {savedMessage && <Callout tone="success">{savedMessage}</Callout>}
      {partialNotice && <Callout tone="warn">{partialNotice}</Callout>}
      {settingsQuery.error && <ErrorNotice code={settingsQuery.error} prefix="读取自动化设置失败" />}
      {settingsQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={settingsQuery.refreshError}
          prefix="后台刷新失败（当前展示已加载内容）"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadSettingsFromServer}>重试</button>}
        />
      )}
      {renameAction.error && <ErrorNotice code={renameAction.error} prefix="保存项目名称失败" />}
      {saveAction.error && <ErrorNotice code={saveAction.error} prefix="保存自动化设置失败" />}

      <form className="ch-settings-form" onSubmit={e => void handleSaveAll(e)}>
        {/* 分组 1：常规 */}
        <section className="ch-settings-group" aria-label="常规">
          <h2 className="ch-settings-group-label">常规</h2>
          <div className="ch-settings-group-card">
            <div className="ch-settings-row">
              <div className="ch-settings-row-info">
                <label className="ch-settings-row-title" htmlFor="ch-project-name-input">
                  <span>项目名称</span>
                  {nameDirty && hasNameChange && <span className="ch-settings-dirty-dot">未保存</span>}
                </label>
                <span className="ch-settings-row-desc">1～160 字，用于工作台与导航栏显示</span>
              </div>
              <div className="ch-settings-row-control">
                <input
                  id="ch-project-name-input"
                  className="ch-input ch-settings-input-md"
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
              </div>
            </div>

            {isExpert && (
              <div className="ch-settings-expert-meta">
                <IdChip value={project.project_id} label="项目 ID" />
                <IdChip value={project.owner_user_id} label="所有者" />
                <span className="ch-code-tag">项目 r{currentRevision}</span>
                <span className="ch-code-tag">权限 r{project.permission_revision}</span>
                <span className="ch-code-tag">策略 r{project.policy_revision}</span>
              </div>
            )}
          </div>
        </section>

        {/* 分组 2：研发与人工测试 */}
        <section className="ch-settings-group" aria-label="研发与人工测试">
          <h2 className="ch-settings-group-label">研发与人工测试</h2>
          <div className="ch-settings-group-card">
            <div className="ch-settings-row">
              <div className="ch-settings-row-info">
                <span className="ch-settings-row-title">默认人工测试</span>
                <span className="ch-settings-row-desc">
                  {humanTestMode === "required" ? "自动验收后需测试人员核验确认再完成" : "自动验收与审查通过后即可完成任务"}
                </span>
              </div>
              <div className="ch-settings-row-control">
                <div className="ch-segmented" role="group" aria-label="默认人工测试策略">
                  {([
                    ["disabled", "无需人工测试"],
                    ["required", "必须人工测试"],
                  ] as const).map(([mode, label]) => (
                    <button
                      key={mode}
                      type="button"
                      disabled={!canManage || savingAll}
                      aria-pressed={humanTestMode === mode}
                      className={`ch-segmented-btn ${humanTestMode === mode ? "active" : ""}`}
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
                      {label}
                    </button>
                  ))}
                </div>
              </div>
            </div>

            {humanTestMode === "required" && (
              <label className="ch-settings-row ch-settings-row-toggle">
                <div className="ch-settings-row-info">
                  <span className="ch-settings-row-title">允许测试人员按需跳过</span>
                  <span className="ch-settings-row-desc">有权限的测试人员可在确认风险后跳过人测</span>
                </div>
                <input
                  type="checkbox"
                  disabled={!canManage || savingAll}
                  checked={Boolean(form.default_human_test_skip_allowed)}
                  onChange={e => {
                    markAutomationDirty();
                    setForm(prev => ({ ...prev, default_human_test_skip_allowed: e.target.checked }));
                  }}
                />
              </label>
            )}

            <label className="ch-settings-row ch-settings-row-toggle">
              <div className="ch-settings-row-info">
                <span className="ch-settings-row-title">允许 Agent 联网查阅公开网页</span>
                <span className="ch-settings-row-desc">经 Hub 查阅公开技术文档，开发与构建容器仍保持断网</span>
              </div>
              <input
                type="checkbox"
                disabled={!canManage || savingAll}
                checked={form.web_access_enabled}
                onChange={e => {
                  markAutomationDirty();
                  setForm(prev => ({ ...prev, web_access_enabled: e.target.checked }));
                }}
              />
            </label>

            {form.web_access_enabled && (
              <div className="ch-settings-row ch-settings-row-stack">
                <div className="ch-settings-row-info">
                  <label className="ch-settings-row-title" htmlFor="ch-web-domains-input">允许访问的域名（可选）</label>
                  <span className="ch-settings-row-desc">每行一个或用逗号分隔，最多 32 个；留空表示不限制公开域名</span>
                </div>
                <textarea
                  id="ch-web-domains-input"
                  className="ch-textarea ch-input-mono"
                  rows={2}
                  disabled={!canManage || savingAll}
                  value={webDomainsText}
                  onChange={e => {
                    markAutomationDirty();
                    setWebDomainsText(e.target.value);
                  }}
                  placeholder={"docs.python.org\nfastapi.tiangolo.com"}
                />
              </div>
            )}
          </div>
        </section>

        {/* 分组 3：预算与自动推进 */}
        <section className="ch-settings-group" aria-label="预算与自动推进">
          <h2 className="ch-settings-group-label">预算与自动推进</h2>
          <div className="ch-settings-group-card">
            <div className="ch-settings-row">
              <div className="ch-settings-row-info">
                <span className="ch-settings-row-title">单任务模型预算上限</span>
                <div className="ch-preset-row">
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
                </div>
              </div>
              <div className="ch-settings-budget-control">
                <input
                  aria-label="单任务预算金额"
                  className="ch-input ch-input-mono ch-settings-input-sm"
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
                <select
                  aria-label="默认币种"
                  className="ch-select ch-settings-select-currency"
                  disabled={!canManage || savingAll}
                  value={form.default_budget_currency}
                  onChange={e => {
                    markAutomationDirty();
                    setForm(prev => ({ ...prev, default_budget_currency: e.target.value as "USD" | "CNY" }));
                  }}
                >
                  <option value="USD">USD ($)</option>
                  <option value="CNY">CNY (¥)</option>
                </select>
              </div>
            </div>

            <div className="ch-settings-row">
              <div className="ch-settings-row-info">
                <span className="ch-settings-row-title">故障自动调查预算</span>
                <span className="ch-settings-row-desc">故障触发自动只读诊断的预算，填 0 关闭</span>
                <div className="ch-preset-row">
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
                      {val === "0" ? "关闭" : `${currencySymbol}${val}`}
                    </button>
                  ))}
                </div>
              </div>
              <div className="ch-settings-row-control">
                <input
                  aria-label="故障调查预算金额"
                  className="ch-input ch-input-mono ch-settings-input-sm"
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
              </div>
            </div>

            <div className="ch-settings-row ch-settings-row-grid">
              <label className="ch-field">
                <span className="ch-field-label">会话自动继续轮数（0～32）</span>
                <input
                  className="ch-input ch-input-mono ch-settings-input-sm"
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
                <span className="ch-field-hint">0 为手动继续；工具与子 Agent 返回不计轮数</span>
              </label>

              <label className="ch-field">
                <span className="ch-field-label">自动返工上限（0～16）</span>
                <input
                  className="ch-input ch-input-mono ch-settings-input-sm"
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
                <span className="ch-field-hint">验收失败或合并冲突时的最多自动修复次数</span>
              </label>
            </div>
          </div>
        </section>

        {/* 分组 4：默认交付目标 */}
        <div className="ch-settings-group">
          <h2 className="ch-settings-group-label">默认交付目标</h2>
          <ProjectDeliveryFields
            hub={hub}
            settings={form}
            disabled={!canManage || savingAll}
            onChange={patch => {
              markAutomationDirty();
              setForm(prev => ({ ...prev, ...patch }));
            }}
          />
        </div>

        {(hasAnyChange || savingAll) && (
          <div className="ch-settings-save-bar">
            <span className="ch-save-status">
              <span className="ch-settings-save-dot" aria-hidden="true" />
              <span>有未保存更改（{changedParts.join("、")}）</span>
            </span>
            <div className="ch-btn-group">
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                disabled={savingAll}
                onClick={resetUnsavedChanges}
              >
                重置
              </button>
              <ActionButton
                type="submit"
                size="sm"
                variant="primary"
                disabled={!canManage || savingAll || Boolean(saveAllDisabledReason)}
                disabledReason={saveAllDisabledReason}
              >
                <IconCheck size={13} />
                <span>{savingAll ? "保存中…" : "保存设置"}</span>
              </ActionButton>
            </div>
          </div>
        )}
      </form>

      {/* 分组 5：环境预授权 */}
      <div className="ch-settings-group">
        <h2 className="ch-settings-group-label">环境预授权</h2>
        <EnvironmentAuthorizationPanel hub={hub} />
      </div>

      {section === "all" && (
        <div className="ch-settings-group">
          <h2 className="ch-settings-group-label">默认代码来源</h2>
          <section className="ch-settings-group-card ch-settings-card-padded">
            <SourceImportSelector
              hub={hub}
              projectId={project.project_id}
              projectRevision={currentRevision}
              sourceId={sourcePreviewId}
              onChangeSourceId={setSourcePreviewId}
            />
          </section>
        </div>
      )}
    </div>
  );
}
