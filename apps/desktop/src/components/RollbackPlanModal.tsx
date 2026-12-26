import { useEffect, useState } from "react";
import { codeOf, objectPath } from "../api";
import { formatBytes } from "../lib/format";
import { explainCode } from "../lib/status";
import type {
  DeliverySummaryItem,
  EnvironmentConfigFileListView,
  EnvironmentConfigFileRef,
  EnvironmentConfigFileView,
  EnvironmentSecretListView,
  EnvironmentSecretView,
  EnvironmentView,
  ResourceVector,
  RollbackPlanResult,
} from "../types";
import type { Hub } from "../useHub";
import { DeploymentResourceFields } from "./DeploymentResourceFields";
import { bytesToBase64 } from "./EnvironmentSecretsPanel";
import { IconAlert } from "./Icons";
import { ModalShell } from "./ModalShell";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid } from "./Primitives";

export interface RollbackTargetSpec {
  kind: "deployment" | "release";
  planItem?: DeliverySummaryItem;
  releaseId: string | null;
  deploymentId?: string | null;
  configRevisionId?: string | null;
  revision?: number;
}

export interface ReleaseHeadingInfo {
  heading: string;
  shortCommit: string;
  createdAt?: string;
}

export function RollbackPlanModal({
  open,
  hub,
  projectId,
  envName,
  bindingId,
  currentEnvRevision,
  envDetail,
  target,
  result,
  currentReleaseInfo,
  targetReleaseInfo,
  availableReleases,
  selectedReleaseId,
  onSelectReleaseId,
  busy,
  error,
  onClose,
  onSubmit,
  onOpenBackups,
}: {
  open: boolean;
  hub: Hub;
  projectId: string;
  envName: string;
  bindingId: string;
  currentEnvRevision?: number;
  envDetail?: EnvironmentView | null;
  target: RollbackTargetSpec | null;
  result: RollbackPlanResult | null;
  currentReleaseInfo: ReleaseHeadingInfo | null;
  targetReleaseInfo: ReleaseHeadingInfo | null;
  availableReleases: { id: string; label: string; isCurrent: boolean }[];
  selectedReleaseId: string;
  onSelectReleaseId: (id: string) => void;
  busy: boolean;
  error: string;
  onClose: () => void;
  onSubmit: (payload: {
    acknowledgeMigrationRisk: boolean;
    reason: string;
    parameters?: Record<string, string>;
    secretRefs?: Record<string, string>;
    configFiles?: Record<string, EnvironmentConfigFileRef>;
    resources?: ResourceVector | null;
    configRevisionId?: string | null;
  }) => void;
  onOpenBackups?: () => void;
}) {
  const [riskAck, setRiskAck] = useState(false);
  const [reason, setReason] = useState("");
  const [params, setParams] = useState<Record<string, string>>({});
  const [secretRefs, setSecretRefs] = useState<Record<string, string>>({});
  const [configFiles, setConfigFiles] = useState<Record<string, EnvironmentConfigFileRef>>({});
  const [resourceDraft, setResourceDraft] = useState<ResourceVector | null>(null);
  const [hubSecrets, setHubSecrets] = useState<EnvironmentSecretView[]>([]);
  const [hubConfigFiles, setHubConfigFiles] = useState<EnvironmentConfigFileView[]>([]);
  const [quickSecretSlot, setQuickSecretSlot] = useState<string | null>(null);
  const [quickSecretText, setQuickSecretText] = useState("");
  const [quickSecretFileB64, setQuickSecretFileB64] = useState("");
  const [quickSecretFilename, setQuickSecretFilename] = useState("");
  const [quickConfigSlot, setQuickConfigSlot] = useState<string | null>(null);
  const [quickConfigText, setQuickConfigText] = useState("");
  const [quickBusy, setQuickBusy] = useState(false);
  const [quickError, setQuickError] = useState("");

  const basePath = objectPath(projectId, "environments", bindingId);
  const isRiskStage = result?.outcome === "migration_risk_confirmation_required";
  const isConfigStage = result?.outcome === "config_needed";
  const isRejectedStage = result?.outcome === "rejected";
  const isHardDbBlock = isRejectedStage && (
    result?.code === "rollback_database_revision_unverified"
    || result?.code === "rollback_database_migration_incompatible"
  );

  // 打开弹窗或切换到新目标时重置表单。
  useEffect(() => {
    if (!open) return;
    setRiskAck(false);
    setReason("");
    setParams({});
    setSecretRefs({});
    setConfigFiles({});
    setResourceDraft(null);
    setQuickSecretSlot(null);
    setQuickConfigSlot(null);
    setQuickError("");
  }, [open, target?.kind, target?.deploymentId, target?.releaseId]);

  // 回滚接口返回 config_needed 时，用服务端返回的建议参数回显并拉取环境密钥与配置文件列表。
  useEffect(() => {
    if (!open || !isConfigStage || !result) return;
    const suggested = result.suggested_parameters ?? {};
    setParams(prev => {
      const next = { ...prev };
      for (const slot of result.missing_parameters ?? []) {
        if (!(slot.name in next) || next[slot.name] === "") {
          next[slot.name] = suggested[slot.name] ?? "";
        }
      }
      return next;
    });
    if (result.resources && !resourceDraft) {
      setResourceDraft(result.resources);
    }
    let active = true;
    void hub.query<EnvironmentSecretListView>(`${basePath}/secrets`, () => active)
      .then(data => { if (active) setHubSecrets(data.items.filter(item => !item.revoked_at)); })
      .catch(() => {});
    void hub.query<EnvironmentConfigFileListView>(`${basePath}/config-files`, () => active)
      .then(data => { if (active) setHubConfigFiles(data.items); })
      .catch(() => {});
    return () => { active = false; };
  }, [open, isConfigStage, result, basePath]);

  const missingParameters = result?.missing_parameters ?? [];
  const missingSecretSlots = result?.missing_secret_slots ?? [];
  const missingConfigFiles = result?.missing_config_files ?? [];
  const effectiveResources = resourceDraft ?? result?.resources ?? envDetail?.resources ?? null;

  const missingParamSlot = missingParameters.find(slot => !(params[slot.name] ?? "").trim());
  const missingSecretSlot = missingSecretSlots.find(slot => !(secretRefs[slot.name] ?? "").trim());
  const missingFileSlot = missingConfigFiles.find(slot => !configFiles[slot.name]?.file_version_id);

  const configIncomplete = isConfigStage
    ? (result?.missing_resources && !effectiveResources
        ? "请填写环境资源配额"
        : missingParamSlot
          ? `请填写参数 ${missingParamSlot.name}`
          : missingSecretSlot
            ? `请为密钥槽位 ${missingSecretSlot.name} 选择密钥`
            : missingFileSlot
              ? `请为配置文件槽位 ${missingFileSlot.name} 选择文件`
              : undefined)
    : undefined;

  const targetMissing = target?.kind === "release" && !selectedReleaseId;
  const confirmDisabled = busy
    || isRejectedStage
    || targetMissing
    || (isRiskStage && !riskAck)
    || Boolean(configIncomplete);

  const confirmDisabledReason = targetMissing
    ? "请先选择要回滚的目标 Release"
    : isRiskStage && !riskAck
      ? "请先勾选确认已核对数据库迁移版本差异与兼容性风险"
      : configIncomplete;

  const handleQuickSecretSave = async (slotName: string, kind: "env" | "file") => {
    if (quickBusy) return;
    setQuickError("");
    setQuickBusy(true);
    try {
      const body = kind === "env"
        ? { name: slotName, kind: "env", value: quickSecretText }
        : { name: slotName, kind: "file", content_base64: quickSecretFileB64, filename: quickSecretFilename || undefined };
      const created = await hub.submitSecret<EnvironmentSecretView>(`${basePath}/secrets`, body);
      setSecretRefs(prev => ({ ...prev, [slotName]: created.secret_ref }));
      setHubSecrets(prev => [created, ...prev]);
      setQuickSecretSlot(null);
      setQuickSecretText("");
      setQuickSecretFileB64("");
      setQuickSecretFilename("");
    } catch (err) {
      setQuickError(codeOf(err));
    } finally {
      setQuickBusy(false);
    }
  };

  const handleQuickConfigSave = async (slotName: string) => {
    if (quickBusy) return;
    setQuickError("");
    setQuickBusy(true);
    try {
      const created = await hub.submitSecret<EnvironmentConfigFileView>(`${basePath}/config-files`, {
        slot_name: slotName,
        content_utf8: quickConfigText,
      });
      setConfigFiles(prev => ({
        ...prev,
        [slotName]: { file_version_id: created.file_version_id, content_sha256: created.content_sha256 },
      }));
      setHubConfigFiles(prev => [created, ...prev]);
      setQuickConfigSlot(null);
      setQuickConfigText("");
    } catch (err) {
      setQuickError(codeOf(err));
    } finally {
      setQuickBusy(false);
    }
  };

  const title = isRejectedStage
    ? "无法生成回滚计划"
    : isRiskStage
      ? "确认数据库兼容风险并生成回滚计划"
      : isConfigStage
        ? "补齐回滚目标版本的运行配置"
        : target?.kind === "release"
          ? "按指定 Release 生成回滚计划"
          : "确认生成回滚部署计划";

  const confirmLabel = isRiskStage
    ? "确认风险并生成回滚计划"
    : isConfigStage
      ? "补齐配置并重试生成回滚计划"
      : "生成回滚计划";

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    if (confirmDisabled || !target) return;
    const cleanParams: Record<string, string> = {};
    for (const [k, v] of Object.entries(params)) {
      if (v !== "") cleanParams[k] = v;
    }
    const cleanSecrets: Record<string, string> = {};
    for (const [k, v] of Object.entries(secretRefs)) {
      if (v.trim() !== "") cleanSecrets[k] = v.trim();
    }
    onSubmit({
      acknowledgeMigrationRisk: isRiskStage ? riskAck : false,
      reason: reason.trim(),
      parameters: Object.keys(cleanParams).length > 0 ? cleanParams : undefined,
      secretRefs: Object.keys(cleanSecrets).length > 0 ? cleanSecrets : undefined,
      configFiles: Object.keys(configFiles).length > 0 ? configFiles : undefined,
      resources: isConfigStage ? effectiveResources : undefined,
      configRevisionId: result?.suggested_config_revision_id ?? target.configRevisionId ?? null,
    });
  };

  return (
    <ModalShell
      open={open && target !== null}
      size={isConfigStage ? "lg" : "md"}
      asForm={!isRejectedStage}
      onSubmit={isRejectedStage ? undefined : handleSubmit}
      busy={busy}
      onClose={onClose}
      bodyClassName="ch-form-stack"
      title={
        <>
          {(isRiskStage || isRejectedStage) && (
            <span style={{ color: isRejectedStage ? "var(--danger-fg)" : "var(--warn-fg)", display: "inline-flex" }}>
              <IconAlert size={16} />
            </span>
          )}
          <span>{title}</span>
        </>
      }
      footer={requestClose => (
        <>
          <button type="button" className="ch-btn" disabled={busy} onClick={requestClose}>
            {isRejectedStage ? "关闭" : "取消"}
          </button>
          {isRejectedStage && isHardDbBlock && onOpenBackups && (
            <button
              type="button"
              className="ch-btn ch-btn-primary"
              onClick={() => {
                onClose();
                onOpenBackups();
              }}
            >
              前往「数据备份」还原数据
            </button>
          )}
          {!isRejectedStage && (
            <ActionButton
              type="submit"
              variant={isRiskStage ? "danger" : "primary"}
              disabled={confirmDisabled}
              disabledReason={confirmDisabledReason}
            >
              {busy ? "正在生成…" : confirmLabel}
            </ActionButton>
          )}
        </>
      )}
    >
      {target && (
        <>
          {isRejectedStage && result ? (
            <Callout
              tone="danger"
              title={
                result.code === "rollback_database_revision_unverified"
                  ? "无法核实当前数据库版本，已阻止回滚"
                  : result.code === "rollback_database_migration_incompatible"
                    ? "目标版本与当前数据库结构不兼容，已阻止回滚"
                    : explainCode(result.code).title
              }
            >
              <div>{result.risk_summary || explainCode(result.code).hint || "当前条件不允许生成应用回滚计划。"}</div>
              {isHardDbBlock && (
                <div style={{ marginTop: 6 }}>
                  应用回滚不会回退数据库结构或业务数据。如需恢复历史业务数据，请前往「数据备份」标签页发起还原。
                </div>
              )}
            </Callout>
          ) : isRiskStage && result ? (
            <Callout tone="warn" title="检测到数据库迁移版本差异（可核对兼容性后确认）">
              <div>
                {result.risk_summary
                  || "当前数据库迁移版本与回滚目标版本不一致。应用回滚只切换应用容器并保留当前数据库版本，请确认目标版本代码兼容当前数据库结构。"}
              </div>
              <div className="ch-muted" style={{ marginTop: 4, fontSize: 12 }}>
                如需还原业务数据，请前往「数据备份」标签页发起还原。
              </div>
            </Callout>
          ) : isConfigStage && result ? (
            <Callout tone="warn" title="回滚目标版本缺少必要的运行配置或配额">
              请补齐下方缺失项（已为您回显历史建议参数），提交后将重新核对并生成回滚计划。
            </Callout>
          ) : (
            <Callout tone="info" title="应用回滚不动业务数据库">
              应用回滚只将应用容器和配置切回目标版本，保留当前数据库版本与数据。如需还原业务数据，请前往「数据备份」执行恢复。
            </Callout>
          )}

          {target.kind === "release" && !isRiskStage && !isConfigStage && !isRejectedStage && (
            <label className="ch-field">
              <span className="ch-field-label">选择要回滚到的有效 Release</span>
              <select
                className="ch-select"
                value={selectedReleaseId}
                disabled={busy}
                onChange={e => onSelectReleaseId(e.target.value)}
                required
              >
                <option value="">请选择目标 Release…</option>
                {availableReleases.map(rel => (
                  <option key={rel.id} value={rel.id}>
                    {rel.label}{rel.isCurrent ? "（当前线上）" : ""}
                  </option>
                ))}
              </select>
            </label>
          )}

          <KeyValueGrid
            items={[
              {
                label: "目标环境",
                value: `${envName}${currentEnvRevision != null ? ` · r${currentEnvRevision}` : ""}`,
              },
              {
                label: "当前线上版本",
                value: currentReleaseInfo ? (
                  <span>
                    <strong>{currentReleaseInfo.heading}</strong>
                    {currentReleaseInfo.shortCommit && (
                      <span className="ch-code-inline" style={{ marginLeft: 6 }}>{currentReleaseInfo.shortCommit}</span>
                    )}
                  </span>
                ) : "—",
              },
              {
                label: "目标回滚版本",
                value: targetReleaseInfo ? (
                  <span>
                    <strong>{targetReleaseInfo.heading}</strong>
                    {targetReleaseInfo.shortCommit && (
                      <span className="ch-code-inline" style={{ marginLeft: 6 }}>{targetReleaseInfo.shortCommit}</span>
                    )}
                  </span>
                ) : "—",
              },
              ...(target.deploymentId ? [{ label: "来源历史部署", value: <IdChip value={target.deploymentId} /> }] : []),
              ...(result?.suggested_config_revision_id || target.configRevisionId ? [{
                label: "参考配置修订",
                value: <IdChip value={result?.suggested_config_revision_id ?? target.configRevisionId ?? undefined} />,
              }] : []),
              ...(result && (result.current_database_revision || result.target_database_revision) ? [
                { label: "当前数据库版本", value: result.current_database_revision ?? "无数据库 / 未上报" },
                { label: "目标版本数据库迁移", value: result.target_database_revision ?? "无数据库" },
              ] : []),
            ]}
          />

          {isConfigStage && result && (
            <div className="ch-card-subtle ch-form-stack">
              {result.missing_resources && (
                <DeploymentResourceFields
                  value={effectiveResources}
                  onChange={setResourceDraft}
                  availableCapacity={result.available_capacity ?? envDetail?.available_capacity ?? null}
                  disabled={busy}
                />
              )}

              {result.suggested_parameters && Object.keys(result.suggested_parameters).length > 0 && (
                <div className="ch-muted" style={{ fontSize: 12 }}>
                  已从历史配置带出 {Object.keys(result.suggested_parameters).length} 项建议参数，可在下方确认或修改。
                </div>
              )}

              {missingParameters.map(slot => (
                <label className="ch-field" key={slot.name}>
                  <span className="ch-field-label">
                    <span className="ch-mono">{slot.name}</span>
                    <span className="ch-muted" style={{ fontSize: 12 }}>
                      （{slot.services.join("、")} · {slot.kind}
                      {result.suggested_parameters?.[slot.name] != null ? " · 已回显历史建议值" : ""}）
                    </span>
                  </span>
                  {slot.allowed_values && slot.allowed_values.length > 0 ? (
                    <select
                      className="ch-select ch-input-mono"
                      value={params[slot.name] ?? ""}
                      disabled={busy}
                      onChange={e => setParams(prev => ({ ...prev, [slot.name]: e.target.value }))}
                      required
                    >
                      <option value="">请选择参数值…</option>
                      {slot.allowed_values.map(val => <option key={val} value={val}>{val}</option>)}
                    </select>
                  ) : slot.kind === "boolean" ? (
                    <select
                      className="ch-select ch-input-mono"
                      value={params[slot.name] ?? ""}
                      disabled={busy}
                      onChange={e => setParams(prev => ({ ...prev, [slot.name]: e.target.value }))}
                      required
                    >
                      <option value="">请选择 true / false…</option>
                      <option value="true">true</option>
                      <option value="false">false</option>
                    </select>
                  ) : (
                    <input
                      className="ch-input ch-input-mono"
                      type={slot.kind === "integer" ? "number" : "text"}
                      min={slot.min_value ?? undefined}
                      max={slot.max_value ?? undefined}
                      value={params[slot.name] ?? ""}
                      disabled={busy}
                      onChange={e => setParams(prev => ({ ...prev, [slot.name]: e.target.value }))}
                      placeholder={slot.kind === "url" ? "https://..." : "请输入参数值"}
                      required
                    />
                  )}
                </label>
              ))}

              {missingSecretSlots.map(slot => {
                const matching = hubSecrets.filter(item => item.kind === slot.kind);
                const fallbackRefs = slot.available_secret_refs ?? [];
                const openQuick = quickSecretSlot === slot.name;
                return (
                  <div className="ch-field" key={slot.name}>
                    <div className="ch-section-head">
                      <span className="ch-field-label">
                        <span className="ch-mono">{slot.name}</span>
                        <span className="ch-code-tag">{slot.kind === "env" ? "环境变量" : "机密文件"}</span>
                        <span className="ch-muted" style={{ fontSize: 12 }}>{slot.services.join("、")}</span>
                      </span>
                      <button
                        type="button"
                        className="ch-btn ch-btn-sm"
                        onClick={() => {
                          setQuickSecretSlot(openQuick ? null : slot.name);
                          setQuickSecretText("");
                          setQuickSecretFileB64("");
                          setQuickSecretFilename("");
                          setQuickError("");
                        }}
                      >
                        {openQuick ? "收起" : slot.kind === "env" ? "去录入" : "去上传"}
                      </button>
                    </div>
                    <select
                      className="ch-select ch-input-mono"
                      value={secretRefs[slot.name] ?? ""}
                      disabled={busy}
                      onChange={e => setSecretRefs(prev => ({ ...prev, [slot.name]: e.target.value }))}
                      required
                    >
                      <option value="">选择 Hub 已登记的密钥版本…</option>
                      {matching.length > 0
                        ? matching.map(item => (
                          <option key={item.secret_version_id} value={item.secret_ref}>
                            {item.name} v{item.version}{item.filename ? ` (${item.filename})` : ""} · {item.secret_ref}
                          </option>
                        ))
                        : fallbackRefs.map(ref => <option key={ref} value={ref}>{ref}</option>)}
                    </select>
                    {openQuick && (
                      <div className="ch-card-subtle" style={{ marginTop: 6, gap: 8 }}>
                        {slot.kind === "env" ? (
                          <input
                            className="ch-input ch-input-mono"
                            type="password"
                            autoComplete="off"
                            value={quickSecretText}
                            onChange={e => setQuickSecretText(e.target.value)}
                            placeholder={`输入 ${slot.name} 的值`}
                          />
                        ) : (
                          <input
                            className="ch-input"
                            type="file"
                            onChange={async e => {
                              const file = e.target.files?.[0];
                              if (!file) return;
                              if (file.size === 0 || file.size > 262_144) {
                                setQuickError("environment_secret_too_large");
                                return;
                              }
                              setQuickError("");
                              setQuickSecretFileB64(bytesToBase64(new Uint8Array(await file.arrayBuffer())));
                              setQuickSecretFilename(file.name.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 255));
                            }}
                          />
                        )}
                        <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
                          <button
                            type="button"
                            className="ch-btn ch-btn-sm ch-btn-primary"
                            disabled={quickBusy || (slot.kind === "env" ? !quickSecretText : !quickSecretFileB64)}
                            onClick={() => void handleQuickSecretSave(slot.name, slot.kind)}
                          >
                            {quickBusy ? "保存中…" : "保存并选用"}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}

              {missingConfigFiles.map(slot => {
                const list = hubConfigFiles.filter(item => item.slot_name === slot.name);
                const choices = list.length > 0 ? list : hubConfigFiles;
                const openQuick = quickConfigSlot === slot.name;
                return (
                  <div className="ch-field" key={slot.name}>
                    <div className="ch-section-head">
                      <span className="ch-field-label">
                        <span className="ch-mono">{slot.name}</span>
                        <span className="ch-code-tag">配置文件</span>
                        <span className="ch-muted" style={{ fontSize: 12 }}>{slot.services.join("、")}</span>
                      </span>
                      <button
                        type="button"
                        className="ch-btn ch-btn-sm"
                        onClick={() => {
                          setQuickConfigSlot(openQuick ? null : slot.name);
                          setQuickConfigText("");
                          setQuickError("");
                        }}
                      >
                        {openQuick ? "收起" : "去上传"}
                      </button>
                    </div>
                    <select
                      className="ch-select ch-input-mono"
                      value={configFiles[slot.name]?.file_version_id ?? ""}
                      disabled={busy}
                      onChange={e => {
                        const picked = hubConfigFiles.find(item => item.file_version_id === e.target.value);
                        setConfigFiles(prev => {
                          const next = { ...prev };
                          if (!picked) delete next[slot.name];
                          else next[slot.name] = { file_version_id: picked.file_version_id, content_sha256: picked.content_sha256 };
                          return next;
                        });
                      }}
                      required
                    >
                      <option value="">选择配置文件版本…</option>
                      {choices.map(item => (
                        <option key={item.file_version_id} value={item.file_version_id}>
                          {item.slot_name} v{item.version} ({formatBytes(item.size_bytes)}) · {item.file_version_id}
                        </option>
                      ))}
                    </select>
                    {openQuick && (
                      <div className="ch-card-subtle" style={{ marginTop: 6, gap: 8 }}>
                        <textarea
                          className="ch-textarea ch-input-mono"
                          rows={4}
                          value={quickConfigText}
                          onChange={e => setQuickConfigText(e.target.value)}
                          placeholder="输入 UTF-8 配置文件内容"
                        />
                        <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
                          <button
                            type="button"
                            className="ch-btn ch-btn-sm ch-btn-primary"
                            disabled={quickBusy}
                            onClick={() => void handleQuickConfigSave(slot.name)}
                          >
                            {quickBusy ? "保存中…" : "保存并选用"}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                );
              })}

              {quickError && <ErrorNotice code={quickError} prefix="快捷保存失败" />}
            </div>
          )}

          {!isRejectedStage && (
            <label className="ch-field">
              <span className="ch-field-label">回滚说明（可选）</span>
              <input
                className="ch-input"
                maxLength={512}
                disabled={busy}
                value={reason}
                onChange={e => setReason(e.target.value)}
                placeholder="例如 新版本接口超时，先切回上一个稳定版本"
              />
            </label>
          )}

          {isRiskStage && (
            <label className="ch-check" style={{ fontSize: 13 }}>
              <input
                type="checkbox"
                checked={riskAck}
                disabled={busy}
                onChange={e => setRiskAck(e.target.checked)}
              />
              <span>我已核对数据库迁移版本差异与兼容性风险，确认生成此应用回滚计划（保留当前数据库版本）。</span>
            </label>
          )}

          {!isRejectedStage && error && <ErrorNotice code={error} prefix="生成回滚计划失败" />}
        </>
      )}
    </ModalShell>
  );
}
