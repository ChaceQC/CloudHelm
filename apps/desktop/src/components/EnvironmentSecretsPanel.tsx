import { useMemo, useRef, useState } from "react";
import { codeOf } from "../api";
import { formatBytes } from "../lib/format";
import { useCommandAction } from "../lib/useCommandAction";
import { useScopedQuery } from "../lib/useScopedQuery";
import "../styles/deploy.css";
import type {
  DeliveryObject,
  EnvironmentConfigFileListView,
  EnvironmentConfigFileView,
  EnvironmentSecretListView,
  EnvironmentSecretView,
  EnvironmentView,
  ReleaseListView,
} from "../types";
import type { Hub } from "../useHub";
import { ConfirmDialog } from "./ConfirmDialog";
import { IconChevronDown, IconPlus, IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, StatusBadge, TimeText } from "./Primitives";

const MAX_SECRET_BYTES = 262_144;
const MAX_CONFIG_FILE_BYTES = 65_536;
const EMPTY_FILE_ERROR = "文件内容为空，不能上传空文件";

interface SecretSlotSuggestion {
  name: string;
  kind: "env" | "file";
  services: string[];
  target: string;
}

interface ConfigSlotSuggestion {
  name: string;
  services: string[];
  target: string;
  required: boolean;
}

interface ReleaseSlotSuggestions {
  releaseId: string | null;
  secrets: SecretSlotSuggestion[];
  configFiles: ConfigSlotSuggestion[];
}

interface SecretGroup {
  name: string;
  latest: EnvironmentSecretView;
  featured: EnvironmentSecretView[];
  history: EnvironmentSecretView[];
  hasUnrevoked: boolean;
}

interface ConfigFileGroup {
  slotName: string;
  latest: EnvironmentConfigFileView;
  featured: EnvironmentConfigFileView[];
  history: EnvironmentConfigFileView[];
}

interface RotatingSecretState {
  name: string;
  currentVersion: number;
  kind: "env" | "file";
}

export function bytesToBase64(bytes: Uint8Array): string {
  let binary = "";
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function asStringArray(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

function parseReleaseSlots(releaseValue: Record<string, unknown> | null, releaseId: string | null): ReleaseSlotSuggestions {
  const runtime = asRecord(releaseValue?.runtime);
  const secretContract = asRecord(runtime?.secret_reference_contract);
  const configContract = asRecord(runtime?.config_file_contract);

  const secrets: SecretSlotSuggestion[] = [];
  if (secretContract) {
    for (const [name, raw] of Object.entries(secretContract)) {
      const spec = asRecord(raw);
      const kind = spec?.kind === "file" ? "file" : "env";
      secrets.push({
        name,
        kind,
        services: asStringArray(spec?.services),
        target: typeof spec?.target === "string" ? spec.target : "",
      });
    }
    secrets.sort((a, b) => a.name.localeCompare(b.name));
  }

  const configFiles: ConfigSlotSuggestion[] = [];
  if (configContract) {
    for (const [name, raw] of Object.entries(configContract)) {
      const spec = asRecord(raw);
      configFiles.push({
        name,
        services: asStringArray(spec?.services),
        target: typeof spec?.target === "string" ? spec.target : "",
        required: spec?.required !== false,
      });
    }
    configFiles.sort((a, b) => a.name.localeCompare(b.name));
  }

  return { releaseId, secrets, configFiles };
}

function VersionStateTags({
  revokedAt,
  liveServices,
  adoptedServices,
  isLatest,
}: {
  revokedAt?: string | null;
  liveServices?: string[];
  adoptedServices?: string[];
  isLatest: boolean;
}) {
  const live = liveServices ?? [];
  const adopted = adoptedServices ?? [];
  const unused = !revokedAt && live.length === 0 && adopted.length === 0;
  return (
    <>
      {live.length > 0 && (
        <StatusBadge
          value="current"
          label={`线上实际生效（${live.join("、")}）`}
        />
      )}
      {adopted.length > 0 && (
        <StatusBadge
          value="ready"
          label={`下次选用（${adopted.join("、")}）`}
        />
      )}
      {unused && (
        <StatusBadge
          value="idle"
          label={isLatest ? "最近上传" : "历史未选用"}
        />
      )}
      {revokedAt && <StatusBadge value="failed" label="已撤销" />}
    </>
  );
}

function groupSecretsByName(items: EnvironmentSecretView[]): SecretGroup[] {
  const map = new Map<string, EnvironmentSecretView[]>();
  for (const item of items) {
    const list = map.get(item.name);
    if (list) list.push(item);
    else map.set(item.name, [item]);
  }
  const groups: SecretGroup[] = [];
  for (const [name, list] of map.entries()) {
    const sorted = [...list].sort((a, b) => b.version - a.version);
    const latest = sorted[0];
    const hasUnrevoked = sorted.some(item => !item.revoked_at);
    const featuredIds = new Set<string>([latest.secret_version_id]);
    for (const item of sorted) {
      if ((item.live_services?.length ?? 0) > 0 || (item.adopted_services?.length ?? 0) > 0) {
        featuredIds.add(item.secret_version_id);
      }
    }
    const featured = sorted.filter(item => featuredIds.has(item.secret_version_id));
    const history = sorted.filter(item => !featuredIds.has(item.secret_version_id));
    groups.push({ name, latest, featured, history, hasUnrevoked });
  }
  groups.sort((a, b) => {
    if (a.hasUnrevoked !== b.hasUnrevoked) return a.hasUnrevoked ? -1 : 1;
    return a.name.localeCompare(b.name);
  });
  return groups;
}

function groupConfigFilesBySlot(items: EnvironmentConfigFileView[]): ConfigFileGroup[] {
  const map = new Map<string, EnvironmentConfigFileView[]>();
  for (const item of items) {
    const list = map.get(item.slot_name);
    if (list) list.push(item);
    else map.set(item.slot_name, [item]);
  }
  const groups: ConfigFileGroup[] = [];
  for (const [slotName, list] of map.entries()) {
    const sorted = [...list].sort((a, b) => b.version - a.version);
    const latest = sorted[0];
    const featuredIds = new Set<string>([latest.file_version_id]);
    for (const item of sorted) {
      if ((item.live_services?.length ?? 0) > 0 || (item.adopted_services?.length ?? 0) > 0) {
        featuredIds.add(item.file_version_id);
      }
    }
    const featured = sorted.filter(item => featuredIds.has(item.file_version_id));
    const history = sorted.filter(item => !featuredIds.has(item.file_version_id));
    groups.push({ slotName, latest, featured, history });
  }
  groups.sort((a, b) => a.slotName.localeCompare(b.slotName));
  return groups;
}

export function EnvironmentSecretsPanel({
  hub,
  projectId,
  bindingId,
  envDetail,
  activeReleaseId,
  onChanged,
}: {
  hub: Hub;
  projectId: string;
  bindingId: string;
  envDetail?: EnvironmentView | null;
  activeReleaseId?: string | null;
  onChanged?: () => void;
}) {
  // 新增 / 轮换密钥表单
  const [secretKind, setSecretKind] = useState<"env" | "file">("env");
  const [secretName, setSecretName] = useState("");
  const [secretValue, setSecretValue] = useState("");
  const [secretMultiline, setSecretMultiline] = useState(false);
  const [secretFileBase64, setSecretFileBase64] = useState("");
  const [secretFilename, setSecretFilename] = useState("");
  const [secretFileSize, setSecretFileSize] = useState(0);
  const [secretFileError, setSecretFileError] = useState("");
  const [rotatingSecret, setRotatingSecret] = useState<RotatingSecretState | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<EnvironmentSecretView | null>(null);

  const secretFormRef = useRef<HTMLFormElement | null>(null);
  const secretInputRef = useRef<HTMLInputElement | null>(null);
  const secretTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const secretFileInputRef = useRef<HTMLInputElement | null>(null);

  // 上传 / 更新配置文件表单
  const [slotName, setSlotName] = useState("");
  const [configText, setConfigText] = useState("");
  const [configFileError, setConfigFileError] = useState("");
  const configFormRef = useRef<HTMLFormElement | null>(null);
  const configTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const configFileInputRef = useRef<HTMLInputElement | null>(null);

  const saveSecretAction = useCommandAction(hub);
  const revokeAction = useCommandAction(hub);
  const saveConfigAction = useCommandAction(hub);

  const canManage = hub.can("project.manage");
  const manageDisabledReason = hub.whyCannot("project.manage");
  const basePath = `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}`;
  const envRev = hub.domainRevs.environments[bindingId] ?? 0;

  const dataQuery = useScopedQuery<{
    secrets: EnvironmentSecretView[];
    configFiles: EnvironmentConfigFileView[];
  }>({
    hub,
    enabled: Boolean(projectId && bindingId),
    resetKey: `${hub.generation ?? ""}\0${basePath}\0secrets-and-configs`,
    deps: [envRev],
    fetcher: async isCurrent => {
      const [secRes, cfgRes] = await Promise.all([
        hub.query<EnvironmentSecretListView>(`${basePath}/secrets`, isCurrent),
        hub.query<EnvironmentConfigFileListView>(`${basePath}/config-files`, isCurrent),
      ]);
      return { secrets: secRes.items, configFiles: cfgRes.items };
    },
  });

  // 读取当前关联 Release 的槽位声明作为名称建议（不阻塞主流程）
  const releaseSlotsQuery = useScopedQuery<ReleaseSlotSuggestions>({
    hub,
    enabled: Boolean(projectId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${activeReleaseId ?? ""}\0release-slots`,
    deps: [hub.domainRevs.delivery],
    fetcher: async isCurrent => {
      try {
        if (activeReleaseId) {
          const detail = await hub.query<DeliveryObject>(
            `/api/projects/${encodeURIComponent(projectId)}/releases/${encodeURIComponent(activeReleaseId)}`,
            isCurrent,
          );
          return parseReleaseSlots(detail.value, activeReleaseId);
        }
        const list = await hub.query<ReleaseListView>(
          `/api/projects/${encodeURIComponent(projectId)}/releases?limit=1`,
          isCurrent,
        );
        const first = list.items[0];
        if (!first) return { releaseId: null, secrets: [], configFiles: [] };
        const parsedFromList = parseReleaseSlots(first.value, first.object_id);
        if (parsedFromList.secrets.length > 0 || parsedFromList.configFiles.length > 0) {
          return parsedFromList;
        }
        const detail = await hub.query<DeliveryObject>(
          `/api/projects/${encodeURIComponent(projectId)}/releases/${encodeURIComponent(first.object_id)}`,
          isCurrent,
        );
        return parseReleaseSlots(detail.value, first.object_id);
      } catch {
        return { releaseId: activeReleaseId ?? null, secrets: [], configFiles: [] };
      }
    },
  });

  const secrets = dataQuery.data?.secrets ?? [];
  const configFiles = dataQuery.data?.configFiles ?? [];
  const loading = dataQuery.loading || dataQuery.refreshing;

  const secretGroups = useMemo(() => groupSecretsByName(secrets), [secrets]);
  const configGroups = useMemo(() => groupConfigFilesBySlot(configFiles), [configFiles]);
  const activeSecretNames = useMemo(
    () => new Set(secretGroups.filter(g => g.hasUnrevoked).map(g => g.name)),
    [secretGroups],
  );
  const configuredSlotNames = useMemo(
    () => new Set(configGroups.map(g => g.slotName)),
    [configGroups],
  );

  const secretSlots = releaseSlotsQuery.data?.secrets ?? [];
  const configSlots = releaseSlotsQuery.data?.configFiles ?? [];

  const saveSecretKey = `env:${bindingId}:secret:save`;
  const savingSecret = saveSecretAction.isRunning(saveSecretKey);
  const revokeActionKey = revokeTarget ? `env:${bindingId}:secret:${revokeTarget.secret_version_id}:revoke` : "";
  const revoking = Boolean(revokeActionKey) && revokeAction.isRunning(revokeActionKey);
  const saveConfigKey = `env:${bindingId}:config-file:save`;
  const savingConfig = saveConfigAction.isRunning(saveConfigKey);

  const focusSecretValueField = (kind: "env" | "file", multiline: boolean) => {
    secretFormRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    window.setTimeout(() => {
      if (kind === "file") {
        secretFileInputRef.current?.focus();
      } else if (multiline) {
        secretTextareaRef.current?.focus();
      } else {
        secretInputRef.current?.focus();
      }
    }, 60);
  };

  const startRotateSecret = (item: EnvironmentSecretView) => {
    setSecretName(item.name);
    setSecretKind(item.kind);
    setSecretValue("");
    setSecretFileBase64("");
    setSecretFilename("");
    setSecretFileSize(0);
    setSecretFileError("");
    saveSecretAction.clearError();
    if (secretFileInputRef.current) secretFileInputRef.current.value = "";
    setRotatingSecret({ name: item.name, currentVersion: item.version, kind: item.kind });
    focusSecretValueField(item.kind, secretMultiline);
  };

  const applySecretSlot = (slot: SecretSlotSuggestion) => {
    setSecretName(slot.name);
    if (secretKind !== slot.kind) {
      setSecretKind(slot.kind);
      setSecretValue("");
      setSecretFileBase64("");
      setSecretFilename("");
      setSecretFileSize(0);
      if (secretFileInputRef.current) secretFileInputRef.current.value = "";
    }
    setSecretFileError("");
    saveSecretAction.clearError();
    const existingGroup = secretGroups.find(g => g.name === slot.name && g.hasUnrevoked);
    setRotatingSecret(
      existingGroup
        ? { name: existingGroup.name, currentVersion: existingGroup.latest.version, kind: slot.kind }
        : null,
    );
    focusSecretValueField(slot.kind, secretMultiline);
  };

  const startUpdateConfigSlot = (item: EnvironmentConfigFileView) => {
    setSlotName(item.slot_name);
    setConfigText(item.content_utf8);
    setConfigFileError("");
    saveConfigAction.clearError();
    configFormRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    window.setTimeout(() => configTextareaRef.current?.focus(), 60);
  };

  const handleSelectSecretFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    setSecretFileError("");
    saveSecretAction.clearError();
    const file = e.target.files?.[0];
    if (!file) {
      setSecretFileBase64("");
      setSecretFilename("");
      setSecretFileSize(0);
      return;
    }
    if (file.size === 0) {
      setSecretFileError(EMPTY_FILE_ERROR);
      setSecretFileBase64("");
      setSecretFilename("");
      setSecretFileSize(0);
      if (secretFileInputRef.current) secretFileInputRef.current.value = "";
      return;
    }
    if (file.size > MAX_SECRET_BYTES) {
      setSecretFileError("environment_secret_too_large");
      setSecretFileBase64("");
      setSecretFilename("");
      setSecretFileSize(0);
      if (secretFileInputRef.current) secretFileInputRef.current.value = "";
      return;
    }
    const buf = await file.arrayBuffer();
    setSecretFileBase64(bytesToBase64(new Uint8Array(buf)));
    setSecretFilename(file.name.replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 255) || "secret.bin");
    setSecretFileSize(file.size);
  };

  const handleSelectConfigFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    setConfigFileError("");
    saveConfigAction.clearError();
    const file = e.target.files?.[0];
    if (!file) return;
    if (file.size === 0) {
      setConfigFileError(EMPTY_FILE_ERROR);
      if (configFileInputRef.current) configFileInputRef.current.value = "";
      return;
    }
    if (file.size > MAX_CONFIG_FILE_BYTES) {
      setConfigFileError("environment_config_file_too_large");
      if (configFileInputRef.current) configFileInputRef.current.value = "";
      return;
    }
    const text = await file.text();
    setConfigText(text);
    if (!slotName.trim()) {
      const inferred = file.name.replace(/\.[^.]+$/, "").replace(/[^A-Za-z0-9._-]/g, "_").slice(0, 64);
      if (inferred) setSlotName(inferred);
    }
  };

  const handleSaveSecret = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canManage || savingSecret) return;
    setSecretFileError("");
    const name = secretName.trim();
    if (!name) return;
    const body = secretKind === "env"
      ? { name, kind: "env", value: secretValue }
      : { name, kind: "file", content_base64: secretFileBase64, filename: secretFilename || undefined };
    const outcome = await saveSecretAction.runCustom(saveSecretKey, async () => {
      try {
        await hub.submitSecret<EnvironmentSecretView>(`${basePath}/secrets`, body);
        return { ok: true };
      } catch (reason) {
        return { ok: false, error: codeOf(reason) };
      }
    });
    if (outcome.ok) {
      setSecretName("");
      setSecretValue("");
      setSecretFileBase64("");
      setSecretFilename("");
      setSecretFileSize(0);
      setRotatingSecret(null);
      if (secretFileInputRef.current) secretFileInputRef.current.value = "";
      dataQuery.reload();
      onChanged?.();
    }
  };

  const handleConfirmRevokeSecret = async () => {
    if (!canManage || !revokeTarget || revoking) return;
    const targetId = revokeTarget.secret_version_id;
    const actionKey = `env:${bindingId}:secret:${targetId}:revoke`;
    const outcome = await revokeAction.runCustom(actionKey, async () => {
      try {
        await hub.submitSecret<EnvironmentSecretView>(
          `${basePath}/secrets/${encodeURIComponent(targetId)}/revoke`,
          {},
        );
        return { ok: true };
      } catch (reason) {
        return { ok: false, error: codeOf(reason) };
      }
    });
    if (outcome.ok) {
      setRevokeTarget(null);
      dataQuery.reload();
      onChanged?.();
    }
  };

  const handleSaveConfigFile = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canManage || savingConfig) return;
    setConfigFileError("");
    const slot = slotName.trim();
    if (!slot) return;
    const outcome = await saveConfigAction.runCustom(saveConfigKey, async () => {
      try {
        await hub.submitSecret<EnvironmentConfigFileView>(`${basePath}/config-files`, {
          slot_name: slot,
          content_utf8: configText,
        });
        return { ok: true };
      } catch (reason) {
        return { ok: false, error: codeOf(reason) };
      }
    });
    if (outcome.ok) {
      setSlotName("");
      setConfigText("");
      if (configFileInputRef.current) configFileInputRef.current.value = "";
      dataQuery.reload();
      onChanged?.();
    }
  };

  const secretError = secretFileError || saveSecretAction.error;
  const configError = configFileError || saveConfigAction.error;

  const secretSubmitDisabled = !canManage
    || savingSecret
    || !secretName.trim()
    || (secretKind === "env" ? !secretValue : !secretFileBase64);

  const secretListId = `env-secret-slots-${bindingId}`;
  const configListId = `env-config-slots-${bindingId}`;

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="ch-section-head">
        <strong>Hub 托管的密钥与配置文件</strong>
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          disabled={loading}
          onClick={dataQuery.reload}
        >
          <IconRefresh size={12} />
          <span>{dataQuery.refreshing ? "刷新中…" : "刷新"}</span>
        </button>
      </div>

      {dataQuery.error && (
        <ErrorNotice
          code={dataQuery.error}
          prefix="读取环境密钥或配置文件失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={dataQuery.reload}>重试</button>}
        />
      )}
      {dataQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={dataQuery.refreshError}
          prefix="后台刷新环境密钥或配置文件失败（仍显示上次结果）"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={dataQuery.reload}>重试</button>}
        />
      )}

      <Callout tone="info" title="状态说明：最近上传 / 下次选用 / 线上实际生效">
        只上传新密钥或新配置文件不会影响线上正在运行的服务。要先在「运行配置」中保存采用（标记为<strong>下次选用</strong>），并在部署完成、节点核对容器后，才会更新<strong>线上实际生效</strong>标记。
        {envDetail?.runtime && envDetail.runtime.observation_status !== "current" && (
          <div style={{ marginTop: 4 }}>
            当前环境现场观测状态为「<StatusBadge value={envDetail.runtime.observation_status} domain="deployment" />」，线上实际生效标记将在节点重新上报后刷新。
          </div>
        )}
      </Callout>

      {/* 环境密钥区 */}
      <section className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <div className="ch-section-head">
          <strong>
            环境密钥（{secretGroups.length} 项{secrets.length !== secretGroups.length ? ` · 共 ${secrets.length} 个版本` : ""}）
          </strong>
          <span className="ch-muted" style={{ fontSize: 12 }}>
            按服务逐项展示「最近上传 / 下次选用 / 线上实际生效」，未选用历史版本折叠归档
          </span>
        </div>

        {secretGroups.length === 0 ? (
          <span className="ch-muted" style={{ fontSize: 12 }}>当前环境还没有登记密钥。</span>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {secretGroups.map(group => {
              const latest = group.latest;
              return (
                <div key={group.name} className="ch-secret-group">
                  <div className="ch-secret-head">
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", minWidth: 0 }}>
                      <span className="ch-mono" style={{ fontWeight: 600 }}>{group.name}</span>
                      <span className="ch-code-tag">{latest.kind === "env" ? "环境变量" : "机密文件"}</span>
                      <span className="ch-muted" style={{ fontSize: 12 }}>
                        最新 v{latest.version} · 共 {group.featured.length + group.history.length} 个版本
                      </span>
                    </div>
                    <div className="ch-btn-group">
                      <ActionButton
                        type="button"
                        size="sm"
                        disabled={!canManage}
                        disabledReason={manageDisabledReason}
                        onClick={() => startRotateSecret(latest)}
                      >
                        <IconRefresh size={12} />
                        <span>{group.hasUnrevoked ? "上传新版本" : "录入新版本"}</span>
                      </ActionButton>
                    </div>
                  </div>

                  <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 6 }}>
                    {group.featured.map(item => {
                      const rowKey = `env:${bindingId}:secret:${item.secret_version_id}:revoke`;
                      const rowRevoking = revokeAction.isRunning(rowKey);
                      const isLatest = item.secret_version_id === latest.secret_version_id;
                      return (
                        <div key={item.secret_version_id} className="ch-secret-history-row">
                          <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0 }}>
                            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                              <span className="ch-code-tag">v{item.version}</span>
                              {item.filename && <span className="ch-mono ch-muted" style={{ fontSize: 12 }}>{item.filename}</span>}
                              <VersionStateTags
                                revokedAt={item.revoked_at}
                                liveServices={item.live_services}
                                adoptedServices={item.adopted_services}
                                isLatest={isLatest}
                              />
                            </div>
                            <div className="ch-muted" style={{ fontSize: 12, display: "flex", gap: 10, flexWrap: "wrap" }}>
                              <span className="ch-mono">{item.secret_ref}</span>
                              <span>{formatBytes(item.size_bytes)}</span>
                              <span className="ch-mono">{item.content_sha256.slice(0, 19)}…</span>
                              <span><TimeText value={item.created_at} /></span>
                            </div>
                          </div>
                          {!item.revoked_at && (
                            <ActionButton
                              type="button"
                              size="sm"
                              variant="danger"
                              disabled={!canManage || revokeAction.running}
                              disabledReason={manageDisabledReason}
                              onClick={() => {
                                revokeAction.clearError();
                                setRevokeTarget(item);
                              }}
                            >
                              {rowRevoking ? "撤销中…" : "撤销"}
                            </ActionButton>
                          )}
                        </div>
                      );
                    })}
                  </div>

                  {group.history.length > 0 && (
                    <details className="ch-disclosure">
                      <summary>
                        <span>其他历史与已撤销版本（{group.history.length}）</span>
                        <IconChevronDown size={14} />
                      </summary>
                      <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                        {group.history.map(oldItem => {
                          const oldKey = `env:${bindingId}:secret:${oldItem.secret_version_id}:revoke`;
                          const oldRevoking = revokeAction.isRunning(oldKey);
                          return (
                            <div key={oldItem.secret_version_id} className="ch-secret-history-row">
                              <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                                <span className="ch-code-tag">v{oldItem.version}</span>
                                <span className="ch-code-tag">{oldItem.kind === "env" ? "环境变量" : "机密文件"}</span>
                                <VersionStateTags
                                  revokedAt={oldItem.revoked_at}
                                  liveServices={oldItem.live_services}
                                  adoptedServices={oldItem.adopted_services}
                                  isLatest={false}
                                />
                                <span className="ch-muted">{formatBytes(oldItem.size_bytes)}</span>
                                <span className="ch-mono ch-muted">{oldItem.content_sha256.slice(0, 14)}…</span>
                                <span className="ch-muted"><TimeText value={oldItem.created_at} /></span>
                              </div>
                              {!oldItem.revoked_at && (
                                <ActionButton
                                  type="button"
                                  size="sm"
                                  variant="danger"
                                  disabled={!canManage || revokeAction.running}
                                  disabledReason={manageDisabledReason}
                                  onClick={() => {
                                    revokeAction.clearError();
                                    setRevokeTarget(oldItem);
                                  }}
                                >
                                  {oldRevoking ? "撤销中…" : "撤销旧版"}
                                </ActionButton>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </details>
                  )}
                </div>
              );
            })}
          </div>
        )}

        <form
          ref={secretFormRef}
          className="ch-form-stack"
          onSubmit={handleSaveSecret}
          style={{ paddingTop: 10, borderTop: "1px solid var(--border-subtle)" }}
        >
          <div className="ch-section-head">
            <strong style={{ fontSize: 13 }}>
              {rotatingSecret ? `轮换密钥：${rotatingSecret.name}` : "新增或轮换密钥"}
            </strong>
            {rotatingSecret && (
              <button
                type="button"
                className="ch-btn ch-btn-sm ch-btn-ghost"
                onClick={() => {
                  setRotatingSecret(null);
                  setSecretName("");
                  setSecretValue("");
                  setSecretFileBase64("");
                  setSecretFilename("");
                  setSecretFileSize(0);
                  if (secretFileInputRef.current) secretFileInputRef.current.value = "";
                }}
              >
                取消轮换
              </button>
            )}
          </div>

          {rotatingSecret && (
            <Callout tone="info">
              正在为 <span className="ch-code-inline">{rotatingSecret.name}</span> 上传新版本（当前最新版本 v{rotatingSecret.currentVersion}）。提交后仅新增一个待用版本，不会改变当前线上服务正在使用的密钥版本；需在「运行配置」选用并完成部署后才会生效。
            </Callout>
          )}

          {secretSlots.length > 0 && (
            <div className="ch-field">
              <span className="ch-field-label">当前版本声明的密钥槽位（点击快速填入，也可手填自定义名）</span>
              <div className="ch-slot-chips">
                {secretSlots.map(slot => {
                  const configured = activeSecretNames.has(slot.name);
                  const selected = secretName.trim() === slot.name;
                  return (
                    <button
                      key={slot.name}
                      type="button"
                      className={`ch-slot-chip${selected ? " active" : ""}`}
                      title={`类型：${slot.kind === "env" ? "环境变量" : "机密文件"}；目标：${slot.target || "—"}${slot.services.length ? `；服务：${slot.services.join("、")}` : ""}`}
                      onClick={() => applySecretSlot(slot)}
                    >
                      <span>{slot.name}</span>
                      <span className="ch-muted">{slot.kind === "env" ? "env" : "file"}</span>
                      <span>{configured ? "✓" : "缺"}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">密钥类型</span>
              <select
                className="ch-select"
                value={secretKind}
                onChange={e => {
                  const next = e.target.value as "env" | "file";
                  setSecretKind(next);
                  setSecretValue("");
                  setSecretFileBase64("");
                  setSecretFilename("");
                  setSecretFileSize(0);
                  setSecretFileError("");
                  saveSecretAction.clearError();
                  if (secretFileInputRef.current) secretFileInputRef.current.value = "";
                }}
              >
                <option value="env">环境变量（文本）</option>
                <option value="file">机密文件（证书 / 密钥文件，≤ 256 KiB）</option>
              </select>
            </label>
            <label className="ch-field">
              <span className="ch-field-label">密钥名称</span>
              <input
                className="ch-input ch-input-mono"
                list={secretSlots.length > 0 ? secretListId : undefined}
                value={secretName}
                onChange={e => {
                  const next = e.target.value;
                  setSecretName(next);
                  if (rotatingSecret && next.trim() !== rotatingSecret.name) {
                    setRotatingSecret(null);
                  }
                  const matched = secretSlots.find(s => s.name === next.trim());
                  if (matched && matched.kind !== secretKind) {
                    setSecretKind(matched.kind);
                  }
                }}
                placeholder={secretKind === "env" ? "例如 OPENAI_API_KEY" : "例如 tls_cert"}
                required
              />
              {secretSlots.length > 0 && (
                <datalist id={secretListId}>
                  {secretSlots.map(s => (
                    <option key={s.name} value={s.name}>
                      {s.kind === "env" ? "环境变量" : "机密文件"}{s.services.length ? ` · ${s.services.join("/")}` : ""}
                    </option>
                  ))}
                </datalist>
              )}
            </label>
          </div>

          {secretKind === "env" ? (
            <div className="ch-field">
              <div className="ch-section-head">
                <span className="ch-field-label">密钥值（提交后立即清空）</span>
                <label className="ch-check" style={{ fontSize: 12 }}>
                  <input
                    type="checkbox"
                    checked={secretMultiline}
                    onChange={e => setSecretMultiline(e.target.checked)}
                  />
                  <span>多行文本（证书 / 私钥）</span>
                </label>
              </div>
              {secretMultiline ? (
                <textarea
                  ref={secretTextareaRef}
                  className="ch-textarea ch-input-mono"
                  rows={5}
                  autoComplete="off"
                  spellCheck={false}
                  value={secretValue}
                  onChange={e => setSecretValue(e.target.value)}
                  placeholder="粘贴多行环境变量密钥（如 PEM 证书或私钥）"
                  required
                />
              ) : (
                <input
                  ref={secretInputRef}
                  className="ch-input ch-input-mono"
                  type="password"
                  autoComplete="off"
                  value={secretValue}
                  onChange={e => setSecretValue(e.target.value)}
                  placeholder={rotatingSecret ? `输入 ${rotatingSecret.name} 的新值` : "输入环境变量密钥值"}
                  required
                />
              )}
              <span className="ch-field-hint">支持单行密码或多行文本，禁止空值与空字节。</span>
            </div>
          ) : (
            <label className="ch-field">
              <span className="ch-field-label">选择机密文件（非空，≤ 256 KiB）</span>
              <input
                ref={secretFileInputRef}
                className="ch-input"
                type="file"
                onChange={e => void handleSelectSecretFile(e)}
                required={!secretFileBase64}
              />
              {secretFilename && (
                <span className="ch-field-hint">
                  已选文件：{secretFilename}（{formatBytes(secretFileSize)}）
                </span>
              )}
            </label>
          )}

          {secretError && <ErrorNotice code={secretError} prefix="保存密钥失败" />}

          <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
            <ActionButton
              type="submit"
              size="sm"
              variant="primary"
              disabled={secretSubmitDisabled}
              disabledReason={manageDisabledReason}
            >
              <IconPlus size={12} />
              <span>{savingSecret ? "加密保存中…" : rotatingSecret ? "保存轮换版本" : "保存新版本"}</span>
            </ActionButton>
          </div>
        </form>
      </section>

      {/* 环境配置文件区 */}
      <section className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        <div className="ch-section-head">
          <strong>
            环境配置文件（{configGroups.length} 个槽位{configFiles.length !== configGroups.length ? ` · 共 ${configFiles.length} 个版本` : ""}）
          </strong>
          <span className="ch-muted" style={{ fontSize: 12 }}>非机密 UTF-8 文本，最大 64 KiB，按槽位挂载为只读文件</span>
        </div>

        {configGroups.length === 0 ? (
          <span className="ch-muted" style={{ fontSize: 12 }}>当前环境还没有上传配置文件。</span>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {configGroups.map(group => {
              const latest = group.latest;
              return (
                <div key={group.slotName} className="ch-secret-group">
                  <div className="ch-secret-head">
                    <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap", minWidth: 0 }}>
                      <span className="ch-mono" style={{ fontWeight: 600 }}>{group.slotName}</span>
                      <span className="ch-muted" style={{ fontSize: 12 }}>
                        最新 v{latest.version} · 共 {group.featured.length + group.history.length} 个版本
                      </span>
                    </div>
                    <ActionButton
                      type="button"
                      size="sm"
                      disabled={!canManage}
                      disabledReason={manageDisabledReason}
                      onClick={() => startUpdateConfigSlot(latest)}
                    >
                      编辑新版本
                    </ActionButton>
                  </div>

                  <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 6 }}>
                    {group.featured.map(file => {
                      const isLatest = file.file_version_id === latest.file_version_id;
                      return (
                        <div key={file.file_version_id} className="ch-secret-history-row" style={{ flexDirection: "column", alignItems: "stretch", gap: 6 }}>
                          <div style={{ display: "flex", flexDirection: "column", gap: 3, minWidth: 0 }}>
                            <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                              <span className="ch-code-tag">v{file.version}</span>
                              <VersionStateTags
                                liveServices={file.live_services}
                                adoptedServices={file.adopted_services}
                                isLatest={isLatest}
                              />
                              <span className="ch-muted" style={{ fontSize: 12 }}>{formatBytes(file.size_bytes)}</span>
                              <span className="ch-muted" style={{ fontSize: 12 }}><TimeText value={file.created_at} /></span>
                            </div>
                            <div className="ch-muted" style={{ fontSize: 12, display: "flex", gap: 10, flexWrap: "wrap" }}>
                              <span className="ch-mono">{file.file_version_id}</span>
                              <span className="ch-mono">{file.content_sha256.slice(0, 19)}…</span>
                            </div>
                          </div>
                          <details className="ch-disclosure">
                            <summary>
                              <span>查看文件内容（v{file.version}）</span>
                              <IconChevronDown size={14} />
                            </summary>
                            <div className="ch-disclosure-body">
                              <pre
                                className="ch-mono"
                                style={{
                                  margin: 0,
                                  padding: 8,
                                  borderRadius: 6,
                                  background: "var(--bg-subtle)",
                                  fontSize: 12,
                                  maxHeight: 220,
                                  overflow: "auto",
                                  whiteSpace: "pre-wrap",
                                }}
                              >
                                {file.content_utf8}
                              </pre>
                            </div>
                          </details>
                        </div>
                      );
                    })}
                  </div>

                  {group.history.length > 0 && (
                    <details className="ch-disclosure">
                      <summary>
                        <span>其他历史版本（{group.history.length}）</span>
                        <IconChevronDown size={14} />
                      </summary>
                      <div className="ch-disclosure-body" style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                        {group.history.map(oldFile => (
                          <details key={oldFile.file_version_id} className="ch-secret-history-row" style={{ display: "block" }}>
                            <summary style={{ cursor: "pointer", display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                              <span className="ch-code-tag">v{oldFile.version}</span>
                              <VersionStateTags
                                liveServices={oldFile.live_services}
                                adoptedServices={oldFile.adopted_services}
                                isLatest={false}
                              />
                              <span className="ch-muted">{formatBytes(oldFile.size_bytes)}</span>
                              <span className="ch-mono ch-muted">{oldFile.content_sha256.slice(0, 14)}…</span>
                              <span className="ch-muted"><TimeText value={oldFile.created_at} /></span>
                            </summary>
                            <pre
                              className="ch-mono"
                              style={{
                                margin: "6px 0 0",
                                padding: 8,
                                borderRadius: 6,
                                background: "var(--bg-subtle)",
                                fontSize: 12,
                                maxHeight: 160,
                                overflow: "auto",
                                whiteSpace: "pre-wrap",
                              }}
                            >
                              {oldFile.content_utf8}
                            </pre>
                          </details>
                        ))}
                      </div>
                    </details>
                  )}
                </div>
              );
            })}
          </div>
        )}

        <form
          ref={configFormRef}
          className="ch-form-stack"
          onSubmit={handleSaveConfigFile}
          style={{ paddingTop: 10, borderTop: "1px solid var(--border-subtle)" }}
        >
          <strong style={{ fontSize: 13 }}>上传或更新配置文件</strong>

          {configSlots.length > 0 && (
            <div className="ch-field">
              <span className="ch-field-label">当前版本声明的配置文件槽位（点击快速填入，也可手填自定义槽位）</span>
              <div className="ch-slot-chips">
                {configSlots.map(slot => {
                  const configured = configuredSlotNames.has(slot.name);
                  const selected = slotName.trim() === slot.name;
                  return (
                    <button
                      key={slot.name}
                      type="button"
                      className={`ch-slot-chip${selected ? " active" : ""}`}
                      title={`挂载路径：${slot.target || "—"}${slot.services.length ? `；服务：${slot.services.join("、")}` : ""}${slot.required ? "（必填）" : "（可选）"}`}
                      onClick={() => {
                        setSlotName(slot.name);
                        setConfigFileError("");
                        saveConfigAction.clearError();
                        const existing = configGroups.find(g => g.slotName === slot.name);
                        if (existing && !configText) {
                          setConfigText(existing.latest.content_utf8);
                        }
                        configTextareaRef.current?.focus();
                      }}
                    >
                      <span>{slot.name}</span>
                      <span>{configured ? "✓" : slot.required ? "缺" : "选"}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">槽位名称</span>
              <input
                className="ch-input ch-input-mono"
                list={configSlots.length > 0 ? configListId : undefined}
                value={slotName}
                onChange={e => setSlotName(e.target.value)}
                placeholder="例如 app_config"
                required
              />
              {configSlots.length > 0 && (
                <datalist id={configListId}>
                  {configSlots.map(s => (
                    <option key={s.name} value={s.name}>
                      {s.target || "配置文件"}{s.services.length ? ` · ${s.services.join("/")}` : ""}
                    </option>
                  ))}
                </datalist>
              )}
            </label>
            <label className="ch-field">
              <span className="ch-field-label">从本地文件载入（可选，非空且 ≤ 64 KiB）</span>
              <input
                ref={configFileInputRef}
                className="ch-input"
                type="file"
                onChange={e => void handleSelectConfigFile(e)}
              />
            </label>
          </div>

          <label className="ch-field">
            <span className="ch-field-label">配置文件内容（UTF-8）</span>
            <textarea
              ref={configTextareaRef}
              className="ch-textarea ch-input-mono"
              rows={5}
              value={configText}
              onChange={e => setConfigText(e.target.value)}
              placeholder="在此编辑配置文件内容，或通过上方选择本地文件导入"
            />
          </label>

          {configError && <ErrorNotice code={configError} prefix="保存配置文件失败" />}

          <div className="ch-btn-group" style={{ justifyContent: "flex-end" }}>
            <ActionButton
              type="submit"
              size="sm"
              variant="primary"
              disabled={!canManage || savingConfig || !slotName.trim()}
              disabledReason={manageDisabledReason}
            >
              <IconPlus size={12} />
              <span>{savingConfig ? "保存中…" : "保存配置文件版本"}</span>
            </ActionButton>
          </div>
        </form>
      </section>

      <ConfirmDialog
        open={revokeTarget !== null}
        title="确认撤销环境密钥？"
        confirmLabel="确认撤销"
        danger
        busy={revoking}
        description={
          revokeTarget && (
            <div className="ch-form-stack">
              <p style={{ margin: 0 }}>
                确定撤销密钥 <span className="ch-code-inline">{revokeTarget.name}</span>（版本{" "}
                <span className="ch-code-inline">v{revokeTarget.version}</span>）？
              </p>
              <p className="ch-muted" style={{ margin: 0 }}>
                撤销后不可恢复。依赖该版本密钥的服务在下次重启或部署时将失效，请先确认已切换到新版本。
              </p>
              {revokeAction.error && <ErrorNotice code={revokeAction.error} prefix="撤销密钥失败" />}
            </div>
          )
        }
        onCancel={() => {
          if (!revoking) {
            setRevokeTarget(null);
            revokeAction.clearError();
          }
        }}
        onConfirm={() => void handleConfirmRevokeSecret()}
      />
    </div>
  );
}
