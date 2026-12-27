import type { EnvironmentConfigFileView, EnvironmentSecretView } from "../../types";

export interface SecretSlotSuggestion {
  name: string;
  kind: "env" | "file";
  services: string[];
  target: string;
}

export interface ConfigSlotSuggestion {
  name: string;
  services: string[];
  target: string;
  required: boolean;
}

export interface ReleaseSlotSuggestions {
  releaseId: string | null;
  secrets: SecretSlotSuggestion[];
  configFiles: ConfigSlotSuggestion[];
}

export interface SecretGroup {
  name: string;
  latest: EnvironmentSecretView;
  featured: EnvironmentSecretView[];
  history: EnvironmentSecretView[];
  hasUnrevoked: boolean;
}

export interface ConfigFileGroup {
  slotName: string;
  latest: EnvironmentConfigFileView;
  featured: EnvironmentConfigFileView[];
  history: EnvironmentConfigFileView[];
}

export interface RotatingSecretState {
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

export function parseReleaseSlots(
  releaseValue: Record<string, unknown> | null,
  releaseId: string | null,
): ReleaseSlotSuggestions {
  const runtime = asRecord(releaseValue?.runtime);
  const secretContract = asRecord(runtime?.secret_reference_contract);
  const configContract = asRecord(runtime?.config_file_contract);

  const secrets: SecretSlotSuggestion[] = [];
  if (secretContract) {
    for (const [name, raw] of Object.entries(secretContract)) {
      const spec = asRecord(raw);
      secrets.push({
        name,
        kind: spec?.kind === "file" ? "file" : "env",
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

export function groupSecretsByName(items: EnvironmentSecretView[]): SecretGroup[] {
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
    groups.push({
      name,
      latest,
      featured: sorted.filter(item => featuredIds.has(item.secret_version_id)),
      history: sorted.filter(item => !featuredIds.has(item.secret_version_id)),
      hasUnrevoked,
    });
  }
  groups.sort((a, b) => (a.hasUnrevoked !== b.hasUnrevoked ? (a.hasUnrevoked ? -1 : 1) : a.name.localeCompare(b.name)));
  return groups;
}

export function groupConfigFilesBySlot(items: EnvironmentConfigFileView[]): ConfigFileGroup[] {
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
    groups.push({
      slotName,
      latest,
      featured: sorted.filter(item => featuredIds.has(item.file_version_id)),
      history: sorted.filter(item => !featuredIds.has(item.file_version_id)),
    });
  }
  groups.sort((a, b) => a.slotName.localeCompare(b.slotName));
  return groups;
}
