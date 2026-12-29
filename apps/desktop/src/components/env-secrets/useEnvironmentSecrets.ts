import { useMemo, useRef, useState } from "react";
import { codeOf } from "../../api";
import { useCommandAction } from "../../lib/useCommandAction";
import { useScopedQuery } from "../../lib/useScopedQuery";
import { preferredScrollBehavior } from "../../lib/windowTheme";
import type {
  DeliveryObject,
  EnvironmentConfigFileListView,
  EnvironmentConfigFileView,
  EnvironmentSecretListView,
  EnvironmentSecretView,
  ReleasePage,
} from "../../types";
import type { Hub } from "../../useHub";
import {
  bytesToBase64,
  groupConfigFilesBySlot,
  groupSecretsByName,
  parseReleaseSlots,
  type ConfigFileGroup,
  type ConfigSlotSuggestion,
  type ReleaseSlotSuggestions,
  type RotatingSecretState,
  type SecretGroup,
  type SecretSlotSuggestion,
} from "./secretHelpers";

export {
  bytesToBase64,
  type ConfigFileGroup,
  type ConfigSlotSuggestion,
  type ReleaseSlotSuggestions,
  type RotatingSecretState,
  type SecretGroup,
  type SecretSlotSuggestion,
};

const MAX_SECRET_BYTES = 262_144;
const MAX_CONFIG_FILE_BYTES = 65_536;
const EMPTY_FILE_ERROR = "文件内容为空，不能上传空文件";

export function useEnvironmentSecrets({
  hub,
  projectId,
  bindingId,
  activeReleaseId,
  onChanged,
}: {
  hub: Hub;
  projectId: string;
  bindingId: string;
  activeReleaseId?: string | null;
  onChanged?: () => void;
}) {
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
  const envRev = (hub.domainRevs.environmentById[bindingId] ?? 0) + hub.domainRevs.environments;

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

  const releaseSlotsQuery = useScopedQuery<ReleaseSlotSuggestions>({
    hub,
    enabled: Boolean(projectId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0${activeReleaseId ?? ""}\0release-slots`,
    deps: [hub.domainRevs.releases],
    fetcher: async isCurrent => {
      try {
        if (activeReleaseId) {
          const detail = await hub.query<DeliveryObject>(
            `/api/projects/${encodeURIComponent(projectId)}/releases/${encodeURIComponent(activeReleaseId)}`,
            isCurrent,
          );
          return parseReleaseSlots(detail.value, activeReleaseId);
        }
        const list = await hub.query<ReleasePage>(
          `/api/projects/${encodeURIComponent(projectId)}/releases?limit=1`,
          isCurrent,
        );
        const first = list.items?.[0];
        if (!first) return { releaseId: null, secrets: [], configFiles: [] };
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

  const clearSecretFileDraft = () => {
    setSecretFileBase64("");
    setSecretFilename("");
    setSecretFileSize(0);
    if (secretFileInputRef.current) secretFileInputRef.current.value = "";
  };

  const focusSecretValueField = (kind: "env" | "file", multiline: boolean) => {
    secretFormRef.current?.scrollIntoView({ behavior: preferredScrollBehavior(), block: "nearest" });
    window.setTimeout(() => {
      if (kind === "file") secretFileInputRef.current?.focus();
      else if (multiline) secretTextareaRef.current?.focus();
      else secretInputRef.current?.focus();
    }, 60);
  };

  const startRotateSecret = (item: EnvironmentSecretView) => {
    setSecretName(item.name); setSecretKind(item.kind); setSecretValue(""); clearSecretFileDraft();
    setSecretFileError(""); saveSecretAction.clearError();
    setRotatingSecret({ name: item.name, currentVersion: item.version, kind: item.kind });
    focusSecretValueField(item.kind, secretMultiline);
  };

  const cancelRotateSecret = () => {
    setRotatingSecret(null); setSecretName(""); setSecretValue(""); clearSecretFileDraft();
  };

  const applySecretSlot = (slot: SecretSlotSuggestion) => {
    setSecretName(slot.name);
    if (secretKind !== slot.kind) { setSecretKind(slot.kind); setSecretValue(""); clearSecretFileDraft(); }
    setSecretFileError(""); saveSecretAction.clearError();
    const existingGroup = secretGroups.find(g => g.name === slot.name && g.hasUnrevoked);
    setRotatingSecret(
      existingGroup ? { name: existingGroup.name, currentVersion: existingGroup.latest.version, kind: slot.kind } : null,
    );
    focusSecretValueField(slot.kind, secretMultiline);
  };

  const startUpdateConfigSlot = (item: EnvironmentConfigFileView) => {
    setSlotName(item.slot_name); setConfigText(item.content_utf8); setConfigFileError(""); saveConfigAction.clearError();
    configFormRef.current?.scrollIntoView({ behavior: preferredScrollBehavior(), block: "nearest" });
    window.setTimeout(() => configTextareaRef.current?.focus(), 60);
  };

  const applyConfigSlot = (slot: ConfigSlotSuggestion) => {
    setSlotName(slot.name); setConfigFileError(""); saveConfigAction.clearError();
    const existing = configGroups.find(g => g.slotName === slot.name);
    if (existing && !configText) setConfigText(existing.latest.content_utf8);
    configTextareaRef.current?.focus();
  };

  const handleSecretKindChange = (next: "env" | "file") => {
    setSecretKind(next); setSecretValue(""); clearSecretFileDraft(); setSecretFileError(""); saveSecretAction.clearError();
  };

  const handleSecretNameChange = (next: string) => {
    setSecretName(next);
    if (rotatingSecret && next.trim() !== rotatingSecret.name) setRotatingSecret(null);
    const matched = secretSlots.find(s => s.name === next.trim());
    if (matched && matched.kind !== secretKind) setSecretKind(matched.kind);
  };

  const handleSelectSecretFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    setSecretFileError("");
    saveSecretAction.clearError();
    const file = e.target.files?.[0];
    if (!file) { clearSecretFileDraft(); return; }
    if (file.size === 0) { setSecretFileError(EMPTY_FILE_ERROR); clearSecretFileDraft(); return; }
    if (file.size > MAX_SECRET_BYTES) { setSecretFileError("environment_secret_too_large"); clearSecretFileDraft(); return; }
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
    setConfigText(await file.text());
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
    if (outcome.ok) { cancelRotateSecret(); dataQuery.reload(); onChanged?.(); }
  };

  const handleConfirmRevokeSecret = async () => {
    if (!canManage || !revokeTarget || revoking) return;
    const targetId = revokeTarget.secret_version_id;
    const actionKey = `env:${bindingId}:secret:${targetId}:revoke`;
    const outcome = await revokeAction.runCustom(actionKey, async () => {
      try {
        await hub.submitSecret<EnvironmentSecretView>(`${basePath}/secrets/${encodeURIComponent(targetId)}/revoke`, {});
        return { ok: true };
      } catch (reason) {
        return { ok: false, error: codeOf(reason) };
      }
    });
    if (outcome.ok) { setRevokeTarget(null); dataQuery.reload(); onChanged?.(); }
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

  return {
    canManage, manageDisabledReason, dataQuery, loading: dataQuery.loading || dataQuery.refreshing,
    secrets, configFiles, secretGroups, configGroups, activeSecretNames, configuredSlotNames,
    secretSlots, configSlots, secretKind, secretName, secretValue, setSecretValue,
    secretMultiline, setSecretMultiline, secretFileBase64, secretFilename, secretFileSize,
    rotatingSecret, revokeTarget, setRevokeTarget, slotName, setSlotName, configText, setConfigText,
    secretFormRef, secretInputRef, secretTextareaRef, secretFileInputRef,
    configFormRef, configTextareaRef, configFileInputRef,
    savingSecret, revoking, savingConfig, revokeAction,
    secretError: secretFileError || saveSecretAction.error,
    configError: configFileError || saveConfigAction.error,
    secretSubmitDisabled: !canManage || savingSecret || !secretName.trim()
      || (secretKind === "env" ? !secretValue : !secretFileBase64),
    startRotateSecret, cancelRotateSecret, applySecretSlot, startUpdateConfigSlot, applyConfigSlot,
    handleSecretKindChange, handleSecretNameChange, handleSelectSecretFile, handleSelectConfigFile,
    handleSaveSecret, handleConfirmRevokeSecret, handleSaveConfigFile,
  };
}
