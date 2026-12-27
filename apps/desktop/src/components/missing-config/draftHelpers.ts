import { clearDraft, readDraft, writeDraft } from "../../lib/drafts";
import type {
  EnvironmentConfigFileRef,
  EnvironmentConfigFileView,
  EnvironmentConfigPreview,
  MissingConfigFileSlot,
  MissingParameterSlot,
  MissingSecretSlot,
} from "../../types";

/**
 * 仅持久化非敏感的配置选择草稿：参数值、已选 secret_ref 引用名、已选配置文件版本引用。
 * 绝不保存任何密钥明文、机密文件二进制或待上传配置正文。
 */
export type MissingConfigDraft = {
  parameters: Record<string, string>;
  secretRefs: Record<string, string>;
  configFiles: Record<string, EnvironmentConfigFileRef>;
};

export type MissingConfigFormState = {
  params: Record<string, string>;
  secrets: Record<string, string>;
  configFiles: Record<string, EnvironmentConfigFileRef>;
};

export function buildDefaultParams(slots: MissingParameterSlot[]): Record<string, string> {
  const init: Record<string, string> = {};
  for (const slot of slots) {
    init[slot.name] = "";
  }
  return init;
}

export function hasNonDefaultConfig(
  state: MissingConfigFormState,
  parameterSlots: MissingParameterSlot[],
): boolean {
  const defaults = buildDefaultParams(parameterSlots);
  for (const slot of parameterSlots) {
    if ((state.params[slot.name] ?? "") !== (defaults[slot.name] ?? "")) return true;
  }
  for (const ref of Object.values(state.secrets)) {
    if (ref.trim()) return true;
  }
  for (const fileRef of Object.values(state.configFiles)) {
    if (fileRef?.file_version_id) return true;
  }
  return false;
}

export function loadMissingConfigDraft(
  key: string,
  parameterSlots: MissingParameterSlot[],
  secretSlots: MissingSecretSlot[],
  configSlots: MissingConfigFileSlot[],
): { state: MissingConfigFormState; restored: boolean } {
  const defaults = buildDefaultParams(parameterSlots);
  const emptyState: MissingConfigFormState = { params: defaults, secrets: {}, configFiles: {} };
  const saved = readDraft<Partial<MissingConfigDraft>>(key);
  if (!saved || typeof saved !== "object") return { state: emptyState, restored: false };

  const nextParams: Record<string, string> = { ...defaults };
  const savedParams = saved.parameters;
  if (savedParams && typeof savedParams === "object") {
    for (const slot of parameterSlots) {
      const candidate = savedParams[slot.name];
      if (typeof candidate !== "string") continue;
      if (slot.allowed_values && slot.allowed_values.length > 0) {
        if (slot.allowed_values.includes(candidate)) nextParams[slot.name] = candidate;
      } else if (slot.kind === "boolean") {
        if (candidate === "true" || candidate === "false") nextParams[slot.name] = candidate;
      } else {
        nextParams[slot.name] = candidate;
      }
    }
  }

  const nextSecrets: Record<string, string> = {};
  const savedSecrets = saved.secretRefs;
  if (savedSecrets && typeof savedSecrets === "object") {
    for (const slot of secretSlots) {
      const ref = savedSecrets[slot.name];
      if (typeof ref === "string" && ref.trim()) nextSecrets[slot.name] = ref;
    }
  }

  const nextConfigFiles: Record<string, EnvironmentConfigFileRef> = {};
  const savedFiles = saved.configFiles;
  if (savedFiles && typeof savedFiles === "object") {
    for (const slot of configSlots) {
      const entry = savedFiles[slot.name];
      if (
        entry
        && typeof entry === "object"
        && typeof entry.file_version_id === "string"
        && entry.file_version_id.trim()
        && typeof entry.content_sha256 === "string"
      ) {
        nextConfigFiles[slot.name] = {
          file_version_id: entry.file_version_id,
          content_sha256: entry.content_sha256,
        };
      }
    }
  }

  const merged: MissingConfigFormState = { params: nextParams, secrets: nextSecrets, configFiles: nextConfigFiles };
  if (!hasNonDefaultConfig(merged, parameterSlots)) {
    clearDraft(key);
    return { state: emptyState, restored: false };
  }
  return { state: merged, restored: true };
}

export function persistNonSensitiveDraft(
  key: string,
  next: MissingConfigFormState,
  missingParameters: MissingParameterSlot[],
  secretSlots: MissingSecretSlot[],
  configSlots: MissingConfigFileSlot[],
) {
  if (!hasNonDefaultConfig(next, missingParameters)) {
    clearDraft(key);
    return;
  }
  const cleanParams: Record<string, string> = {};
  for (const slot of missingParameters) {
    if (typeof next.params[slot.name] === "string") cleanParams[slot.name] = next.params[slot.name];
  }
  const cleanSecrets: Record<string, string> = {};
  for (const slot of secretSlots) {
    const ref = next.secrets[slot.name];
    if (typeof ref === "string" && ref.trim()) cleanSecrets[slot.name] = ref;
  }
  const cleanFiles: Record<string, EnvironmentConfigFileRef> = {};
  for (const slot of configSlots) {
    const fileRef = next.configFiles[slot.name];
    if (fileRef?.file_version_id) {
      cleanFiles[slot.name] = {
        file_version_id: fileRef.file_version_id,
        content_sha256: fileRef.content_sha256,
      };
    }
  }
  writeDraft<MissingConfigDraft>(key, {
    parameters: cleanParams,
    secretRefs: cleanSecrets,
    configFiles: cleanFiles,
  });
}

export function extractPreviewBindings(
  preview: EnvironmentConfigPreview,
  hubConfigFiles: EnvironmentConfigFileView[],
) {
  const params: Record<string, string> = {};
  const secrets: Record<string, string> = {};
  const configFiles: Record<string, EnvironmentConfigFileRef> = {};
  const clearedFiles: string[] = [];
  let allFilesMatched = true;

  for (const item of preview.items) {
    if (item.scope === "runtime_parameter") {
      if ((item.status === "reused" || item.status === "defaulted") && item.next_value != null) {
        params[item.source_name] = item.next_value;
      }
    } else if (item.scope === "runtime_secret_env" || item.scope === "runtime_secret_file") {
      if (item.status === "reused" && item.next_value) {
        secrets[item.source_name] = item.next_value;
      }
    } else if (item.scope === "runtime_config_file") {
      if (item.status === "reused" && item.next_value) {
        const matched = hubConfigFiles.find(f => f.file_version_id === item.next_value);
        if (matched) {
          configFiles[item.source_name] = {
            file_version_id: matched.file_version_id,
            content_sha256: matched.content_sha256,
          };
        } else {
          allFilesMatched = false;
        }
      } else if (item.status === "unmounted" && !clearedFiles.includes(item.source_name)) {
        clearedFiles.push(item.source_name);
      }
    }
  }

  return { params, secrets, configFiles, clearedFiles, allFilesMatched };
}

export function findIncompleteConfigReason(args: {
  viewMode: "missing" | "all";
  resources: unknown;
  belowMinimum: boolean;
  paramContract: Record<string, { default?: string }>;
  secretContract: Record<string, unknown>;
  configFileContract: Record<string, { required?: boolean }>;
  fullParams: Record<string, string>;
  fullSecrets: Record<string, string>;
  fullFiles: Record<string, EnvironmentConfigFileRef>;
  missingParameters: MissingParameterSlot[];
  secretSlots: MissingSecretSlot[];
  configSlots: MissingConfigFileSlot[];
  params: Record<string, string>;
  secrets: Record<string, string>;
  configFiles: Record<string, EnvironmentConfigFileRef>;
}): string | undefined {
  if (args.belowMinimum) {
    return "资源配额低于当前单安装节点的固定硬上限，请调整或恢复推荐配额";
  }
  if (args.viewMode === "all") {
    if (!args.resources) return "请填写环境资源配额";
    for (const [slotName, slot] of Object.entries(args.paramContract)) {
      if (slot.default == null && !(args.fullParams[slotName] ?? "").trim()) return `请填写参数 ${slotName}`;
    }
    for (const slotName of Object.keys(args.secretContract)) {
      if (!(args.fullSecrets[slotName] ?? "").trim()) return `请为密钥槽位 ${slotName} 选择或录入密钥`;
    }
    for (const [slotName, slot] of Object.entries(args.configFileContract)) {
      if (slot.required !== false && !args.fullFiles[slotName]?.file_version_id) {
        return `请为配置文件槽位 ${slotName} 选择或上传文件`;
      }
    }
    return undefined;
  }
  for (const slot of args.missingParameters) {
    if (!(args.params[slot.name] ?? "").trim()) return `请填写参数 ${slot.name}`;
  }
  for (const slot of args.secretSlots) {
    if (!(args.secrets[slot.name] ?? "").trim()) return `请为密钥槽位 ${slot.name} 选择或录入密钥`;
  }
  for (const slot of args.configSlots) {
    if (!args.configFiles[slot.name]?.file_version_id) return `请为配置文件槽位 ${slot.name} 选择或上传文件`;
  }
  return undefined;
}
