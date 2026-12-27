import { useEffect, useMemo, useRef, useState } from "react";
import { codeOf, objectPath } from "../../api";
import { clearDraft, makeDraftKey } from "../../lib/drafts";
import type {
  EnvironmentConfigFileListView,
  EnvironmentConfigFileRef,
  EnvironmentConfigFileView,
  EnvironmentConfigPreview,
  EnvironmentSecretListView,
  EnvironmentSecretView,
  EnvironmentView,
  Json,
  MissingConfigFileSlot,
  MissingParameterSlot,
  MissingSecretSlot,
  PrepareDeploymentResult,
  RegistryImageSource,
  ResourceVector,
} from "../../types";
import type { Hub } from "../../useHub";
import type { ConfigFileSlotSpec, ParamSlotSpec, SecretSlotSpec } from "../DeliveryConfigFields";
import { meetsMinimumResources, resolveDefaultResources } from "../DeploymentResourceFields";
import {
  buildDefaultParams,
  extractPreviewBindings,
  findIncompleteConfigReason,
  loadMissingConfigDraft,
  persistNonSensitiveDraft,
  type MissingConfigFormState,
} from "./draftHelpers";
import { submitMissingConfig } from "./submitMissingConfig";

export type MissingConfigRegistrySource = Partial<RegistryImageSource>
  & Pick<RegistryImageSource, "role" | "registry_host" | "repository" | "manifest_digest" | "config_digest">;

export interface UseMissingConfigFormOptions {
  hub: Hub;
  projectId: string;
  bindingId: string;
  releaseId: string;
  deliveryId?: string | null;
  todoId?: string | null;
  missingParameters: MissingParameterSlot[];
  missingSecretSlots: MissingSecretSlot[] | undefined;
  missingConfigFiles?: MissingConfigFileSlot[];
  initialResources: ResourceVector | null;
  onResourcesChange?: (value: ResourceVector | null) => void;
  availableCapacity: ResourceVector | null;
  recommendedResources?: ResourceVector | null;
  minimumResources?: ResourceVector | null;
  envDetail?: EnvironmentView | null;
  registrySources?: MissingConfigRegistrySource[];
  allowDatabaseRestart?: boolean;
  disabledReason?: string;
  submitLabel?: string;
  onPrepared?: (result: PrepareDeploymentResult) => void;
}

export function useMissingConfigForm({
  hub,
  projectId,
  bindingId,
  releaseId,
  deliveryId = null,
  todoId = null,
  missingParameters,
  missingSecretSlots,
  missingConfigFiles = [],
  initialResources,
  onResourcesChange,
  availableCapacity,
  recommendedResources: propRecommended = null,
  minimumResources: propMinimum = null,
  registrySources,
  allowDatabaseRestart = false,
  disabledReason,
  submitLabel,
  onPrepared,
}: UseMissingConfigFormOptions) {
  const secretSlots = missingSecretSlots ?? [];
  const configSlots = missingConfigFiles ?? [];
  const effectiveSubmitLabel = submitLabel ?? (deliveryId && !onPrepared ? "保存并采用配置" : "保存并生成计划");

  const [viewMode, setViewMode] = useState<"missing" | "all">("missing");
  const [relDetail, setRelDetail] = useState<Json | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [fullParams, setFullParams] = useState<Record<string, string>>({});
  const [fullSecrets, setFullSecrets] = useState<Record<string, string>>({});
  const [fullFiles, setFullFiles] = useState<Record<string, EnvironmentConfigFileRef>>({});
  const [fullClearedFiles, setFullClearedFiles] = useState<string[]>([]);
  const [fullInitialized, setFullInitialized] = useState(false);

  const draftKey = useMemo(
    () => makeDraftKey("missing-config", projectId, bindingId, releaseId, deliveryId ?? "", todoId ?? ""),
    [projectId, bindingId, releaseId, deliveryId, todoId],
  );
  const initialDraft = useMemo(
    () => loadMissingConfigDraft(draftKey, missingParameters, secretSlots, configSlots),
    [],
  );
  const [formState, setFormState] = useState<MissingConfigFormState>(initialDraft.state);
  const [resourceDraft, setResourceDraft] = useState<ResourceVector | null>(null);
  const [configPreview, setConfigPreview] = useState<EnvironmentConfigPreview | null>(null);
  const [restoredDraft, setRestoredDraft] = useState<boolean>(initialDraft.restored);
  const [hubSecrets, setHubSecrets] = useState<EnvironmentSecretView[]>([]);
  const [hubConfigFiles, setHubConfigFiles] = useState<EnvironmentConfigFileView[]>([]);
  const [reloadInputs, setReloadInputs] = useState(0);
  const [adoptedMessage, setAdoptedMessage] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [quickBusy, setQuickBusy] = useState(false);

  const formRef = useRef<MissingConfigFormState>(formState);
  formRef.current = formState;
  const draftKeyRef = useRef<string>(draftKey);
  draftKeyRef.current = draftKey;
  const prevDraftKeyRef = useRef<string>(draftKey);
  const basePath = `/api/projects/${encodeURIComponent(projectId)}/environments/${encodeURIComponent(bindingId)}`;

  const effectiveRecommended = configPreview?.recommended_resources ?? propRecommended ?? null;
  const effectiveMinimum = configPreview?.minimum_resources ?? propMinimum ?? null;
  const effectiveAvailableCapacity = configPreview?.available_capacity ?? availableCapacity;

  const resolvedResources = useMemo(
    () => resolveDefaultResources({
      draft: resourceDraft,
      saved: initialResources ?? configPreview?.resources ?? null,
      recommended: effectiveRecommended,
      minimum: effectiveMinimum,
      missingResources: configPreview?.missing_resources,
    }),
    [resourceDraft, initialResources, configPreview?.resources, configPreview?.missing_resources, effectiveRecommended, effectiveMinimum],
  );
  const resources = resolvedResources.value;

  const handleResourcesChange = (next: ResourceVector | null) => {
    setResourceDraft(next);
    onResourcesChange?.(next);
  };

  const updateFormState = (updater: (prev: MissingConfigFormState) => MissingConfigFormState) => {
    const next = updater(formRef.current);
    formRef.current = next;
    setFormState(next);
    setRestoredDraft(false);
    persistNonSensitiveDraft(draftKeyRef.current, next, missingParameters, secretSlots, configSlots);
  };

  const resetDraft = () => {
    clearDraft(draftKeyRef.current);
    setResourceDraft(null);
    const defaults: MissingConfigFormState = {
      params: buildDefaultParams(missingParameters),
      secrets: {},
      configFiles: {},
    };
    formRef.current = defaults;
    setFormState(defaults);
    setRestoredDraft(false);
  };

  useEffect(() => {
    if (prevDraftKeyRef.current === draftKey) return;
    prevDraftKeyRef.current = draftKey;
    setResourceDraft(null);
    const loaded = loadMissingConfigDraft(draftKey, missingParameters, secretSlots, configSlots);
    formRef.current = loaded.state;
    setFormState(loaded.state);
    setRestoredDraft(loaded.restored);
    setError("");
  }, [draftKey]);

  const parameterNamesKey = missingParameters.map(slot => slot.name).join("\u0000");
  useEffect(() => {
    const defaults = buildDefaultParams(missingParameters);
    let changed = false;
    const nextParams = { ...formRef.current.params };
    for (const slot of missingParameters) {
      if (!(slot.name in nextParams)) {
        nextParams[slot.name] = defaults[slot.name];
        changed = true;
      }
    }
    if (changed) {
      const next: MissingConfigFormState = { ...formRef.current, params: nextParams };
      formRef.current = next;
      setFormState(next);
    }
  }, [parameterNamesKey]);

  useEffect(() => {
    if (!projectId || !bindingId) return;
    let active = true;
    void hub.query<EnvironmentSecretListView>(`${basePath}/secrets`, () => active)
      .then(data => { if (active) setHubSecrets(data.items.filter(item => !item.revoked_at)); })
      .catch(() => {});
    void hub.query<EnvironmentConfigFileListView>(`${basePath}/config-files`, () => active)
      .then(data => { if (active) setHubConfigFiles(data.items); })
      .catch(() => {});
    if (releaseId) {
      setPreviewLoading(true);
      setPreviewError("");
      const q = new URLSearchParams({ release_id: releaseId });
      if (deliveryId) q.set("delivery_id", deliveryId);
      void hub.query<EnvironmentConfigPreview>(`${basePath}/config-preview?${q.toString()}`, () => active)
        .then(data => { if (active) setConfigPreview(data); })
        .catch(reason => { if (active) { setConfigPreview(null); setPreviewError(codeOf(reason)); } })
        .finally(() => { if (active) setPreviewLoading(false); });
      void hub.query<Json>(objectPath(projectId, "releases", releaseId), () => active)
        .then(data => { if (active) setRelDetail(data); })
        .catch(() => { if (active) setRelDetail(null); });
    } else {
      setConfigPreview(null);
      setRelDetail(null);
    }
    return () => { active = false; };
  }, [basePath, projectId, bindingId, releaseId, deliveryId, reloadInputs]);

  useEffect(() => {
    setFullInitialized(false); setFullParams({}); setFullSecrets({}); setFullFiles({}); setFullClearedFiles([]);
  }, [bindingId, releaseId, deliveryId]);

  useEffect(() => {
    if (!configPreview || fullInitialized) return;
    const base = extractPreviewBindings(configPreview, hubConfigFiles);
    for (const [k, v] of Object.entries(formRef.current.params)) { if (v.trim() !== "") base.params[k] = v; }
    for (const [k, v] of Object.entries(formRef.current.secrets)) { if (v.trim() !== "") base.secrets[k] = v; }
    for (const [k, v] of Object.entries(formRef.current.configFiles)) { if (v?.file_version_id) base.configFiles[k] = v; }
    setFullParams(base.params); setFullSecrets(base.secrets); setFullFiles(base.configFiles);
    setFullClearedFiles(base.clearedFiles); setFullInitialized(true);
  }, [configPreview, hubConfigFiles, fullInitialized]);

  const relRuntime = ((relDetail?.value as Json | undefined)?.runtime as Json | undefined) ?? {};
  const paramContract = (relRuntime.parameter_contract as Record<string, ParamSlotSpec> | undefined) ?? {};
  const secretContract = (relRuntime.secret_reference_contract as Record<string, SecretSlotSpec> | undefined) ?? {};
  const configFileContract = (relRuntime.config_file_contract as Record<string, ConfigFileSlotSpec> | undefined) ?? {};
  const { params, secrets, configFiles } = formState;

  const incomplete = useMemo(
    () => findIncompleteConfigReason({
      viewMode,
      resources,
      belowMinimum: Boolean(effectiveMinimum && resources && !meetsMinimumResources(resources, effectiveMinimum)),
      paramContract,
      secretContract,
      configFileContract,
      fullParams,
      fullSecrets,
      fullFiles,
      missingParameters,
      secretSlots,
      configSlots,
      params,
      secrets,
      configFiles,
    }),
    [
      viewMode, resources, effectiveMinimum, paramContract, secretContract, configFileContract,
      fullParams, fullSecrets, fullFiles, missingParameters, secretSlots, configSlots, params, secrets, configFiles,
    ],
  );

  const handleQuickSecretSave = async (
    slotName: string,
    kind: "env" | "file",
    payload: { text: string; fileB64: string; filename: string },
  ): Promise<boolean> => {
    if (quickBusy) return false;
    setError("");
    setQuickBusy(true);
    try {
      const body = kind === "env"
        ? { name: slotName, kind: "env", value: payload.text }
        : { name: slotName, kind: "file", content_base64: payload.fileB64, filename: payload.filename || undefined };
      const created = await hub.submitSecret<EnvironmentSecretView>(`${basePath}/secrets`, body);
      updateFormState(prev => ({ ...prev, secrets: { ...prev.secrets, [slotName]: created.secret_ref } }));
      setReloadInputs(n => n + 1);
      return true;
    } catch (reason) {
      setError(codeOf(reason));
      return false;
    } finally {
      setQuickBusy(false);
    }
  };

  const handleQuickConfigSave = async (slotName: string, contentUtf8: string): Promise<boolean> => {
    if (quickBusy) return false;
    setError("");
    setQuickBusy(true);
    try {
      const created = await hub.submitSecret<EnvironmentConfigFileView>(`${basePath}/config-files`, {
        slot_name: slotName,
        content_utf8: contentUtf8,
      });
      updateFormState(prev => ({
        ...prev,
        configFiles: {
          ...prev.configFiles,
          [slotName]: { file_version_id: created.file_version_id, content_sha256: created.content_sha256 },
        },
      }));
      setReloadInputs(n => n + 1);
      return true;
    } catch (reason) {
      setError(codeOf(reason));
      return false;
    } finally {
      setQuickBusy(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (disabledReason || incomplete) return;
    setError("");
    setAdoptedMessage("");
    setSubmitting(true);
    const submitKey = draftKeyRef.current;
    const outcome = await submitMissingConfig({
      hub, basePath, releaseId, deliveryId, viewMode, configPreview, hubConfigFiles,
      resources, params, secrets, configFiles, fullParams, fullSecrets, fullFiles,
      fullClearedFiles, registrySources, allowDatabaseRestart, submitKey, onPrepared,
    });
    setSubmitting(false);
    if (outcome.clearedDraft && draftKeyRef.current === submitKey) setRestoredDraft(false);
    if (outcome.adoptedMessage) setAdoptedMessage(outcome.adoptedMessage);
    if (outcome.error) setError(outcome.error);
  };

  return {
    secretSlots, configSlots, effectiveSubmitLabel, viewMode, setViewMode,
    previewLoading, previewError, configPreview,
    fullParams, setFullParams, fullSecrets, setFullSecrets, fullFiles, setFullFiles,
    fullClearedFiles, setFullClearedFiles,
    params, secrets, configFiles, updateFormState, resetDraft, restoredDraft,
    resources, usingRecommendedResources: resolvedResources.usingRecommended,
    effectiveAvailableCapacity, effectiveRecommended, effectiveMinimum,
    handleResourcesChange, hubSecrets, hubConfigFiles, reloadInputs: () => setReloadInputs(n => n + 1),
    paramContract, secretContract, configFileContract,
    incomplete, quickBusy, submitting, error, setError, adoptedMessage,
    handleQuickSecretSave, handleQuickConfigSave, handleSubmit,
  };
}
