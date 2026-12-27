import { clearDraft } from "../../lib/drafts";
import type {
  EnvironmentConfigFileRef,
  EnvironmentConfigFileView,
  EnvironmentConfigPreview,
  PrepareDeploymentResult,
  ResourceVector,
} from "../../types";
import type { Hub } from "../../useHub";
import { extractPreviewBindings } from "./draftHelpers";
import type { MissingConfigRegistrySource } from "./useMissingConfigForm";

export interface SubmitMissingConfigParams {
  hub: Hub;
  basePath: string;
  releaseId: string;
  deliveryId: string | null;
  viewMode: "missing" | "all";
  configPreview: EnvironmentConfigPreview | null;
  hubConfigFiles: EnvironmentConfigFileView[];
  resources: ResourceVector | null;
  params: Record<string, string>;
  secrets: Record<string, string>;
  configFiles: Record<string, EnvironmentConfigFileRef>;
  fullParams: Record<string, string>;
  fullSecrets: Record<string, string>;
  fullFiles: Record<string, EnvironmentConfigFileRef>;
  fullClearedFiles: string[];
  registrySources?: MissingConfigRegistrySource[];
  allowDatabaseRestart: boolean;
  submitKey: string;
  onPrepared?: (result: PrepareDeploymentResult) => void;
}

export interface SubmitMissingConfigResult {
  clearedDraft: boolean;
  adoptedMessage?: string;
  error?: string;
}

export async function submitMissingConfig(
  input: SubmitMissingConfigParams,
): Promise<SubmitMissingConfigResult> {
  const {
    hub, basePath, releaseId, deliveryId, viewMode, configPreview, hubConfigFiles,
    resources, params, secrets, configFiles, fullParams, fullSecrets, fullFiles,
    fullClearedFiles, registrySources, allowDatabaseRestart, submitKey, onPrepared,
  } = input;

  if (viewMode === "all" && configPreview && resources) {
    const nextRevId = `cfg-${crypto.randomUUID()}`;
    const cleanParams: Record<string, string> = {};
    for (const [k, v] of Object.entries(fullParams)) { if (v !== "") cleanParams[k] = v; }
    const cleanSecrets: Record<string, string> = {};
    for (const [k, v] of Object.entries(fullSecrets)) { if (v.trim() !== "") cleanSecrets[k] = v.trim(); }
    const cleanFiles: Record<string, EnvironmentConfigFileRef> = {};
    for (const [k, v] of Object.entries(fullFiles)) {
      if (!fullClearedFiles.includes(k) && v?.file_version_id) cleanFiles[k] = v;
    }

    const adoptOutcome = await hub.command(`${basePath}/configurations`, {
      release_id: releaseId,
      expected_config_revision: configPreview.expected_config_revision,
      configuration: {
        config_revision_id: nextRevId,
        parameters: cleanParams,
        secret_refs: cleanSecrets,
        config_files: cleanFiles,
      },
      resources,
      ...(deliveryId ? { delivery_id: deliveryId } : {}),
      ...(fullClearedFiles.length > 0 ? { clear_config_files: fullClearedFiles } : {}),
    });
    if (!adoptOutcome.ok) {
      return { clearedDraft: false, error: adoptOutcome.error || "保存配置未通过" };
    }
    if (!onPrepared) {
      clearDraft(submitKey);
      void hub.refresh();
      void hub.refreshInbox();
      return {
        clearedDraft: true,
        adoptedMessage: deliveryId
          ? "已保存并采用全部配置，后端将按原交付和原 Release 续跑部署准备。"
          : "已保存并采用最新运行配置。",
      };
    }

    const prepBody: Record<string, unknown> = { release_id: releaseId, config_revision_id: nextRevId, resources };
    if (deliveryId) prepBody.delivery_id = deliveryId;
    if (registrySources && registrySources.length > 0) prepBody.registry_sources = registrySources;
    if (allowDatabaseRestart) prepBody.allow_database_restart = true;
    const prepOutcome = await hub.command(`${basePath}/prepare-deployment`, prepBody);
    if (prepOutcome.ok && prepOutcome.receipt) {
      const result = prepOutcome.receipt.result as unknown as PrepareDeploymentResult;
      const planned = result.outcome === "planned";
      if (planned) {
        clearDraft(submitKey);
        void hub.refreshInbox();
      }
      onPrepared(result);
      return { clearedDraft: planned };
    }
    return { clearedDraft: false, error: prepOutcome.error };
  }

  if (deliveryId && !onPrepared && configPreview && resources) {
    const merged = extractPreviewBindings(configPreview, hubConfigFiles);
    if (merged.allFilesMatched) {
      Object.assign(merged.params, params);
      Object.assign(merged.secrets, secrets);
      Object.assign(merged.configFiles, configFiles);
      const adoptOutcome = await hub.command(`${basePath}/configurations`, {
        release_id: releaseId,
        expected_config_revision: configPreview.expected_config_revision,
        configuration: {
          config_revision_id: `cfg-${crypto.randomUUID()}`,
          parameters: merged.params,
          secret_refs: merged.secrets,
          config_files: merged.configFiles,
        },
        resources,
        delivery_id: deliveryId,
        ...(merged.clearedFiles.length > 0 ? { clear_config_files: merged.clearedFiles } : {}),
      });
      if (adoptOutcome.ok) {
        clearDraft(submitKey);
        void hub.refresh();
        void hub.refreshInbox();
        return {
          clearedDraft: true,
          adoptedMessage: "已保存并采用配置，后端将按原交付和原 Release 续跑部署准备。",
        };
      }
      return { clearedDraft: false, error: adoptOutcome.error };
    }
  }

  const body: Record<string, unknown> = {
    release_id: releaseId,
    resources,
    parameters: params,
    secret_refs: secrets,
    config_files: configFiles,
  };
  if (deliveryId) body.delivery_id = deliveryId;
  if (registrySources && registrySources.length > 0) body.registry_sources = registrySources;
  if (allowDatabaseRestart) body.allow_database_restart = true;

  const outcome = await hub.command(`${basePath}/prepare-deployment`, body);
  if (outcome.ok && outcome.receipt) {
    const result = outcome.receipt.result as unknown as PrepareDeploymentResult;
    if (result.outcome === "planned") {
      clearDraft(submitKey);
      void hub.refreshInbox();
      onPrepared?.(result);
      return {
        clearedDraft: true,
        adoptedMessage: deliveryId && !onPrepared
          ? "已保存配置并完成部署准备，后端将按原交付和原 Release 继续推进。"
          : undefined,
      };
    }
    if (result.outcome === "config_needed") {
      if (!onPrepared) void hub.refreshInbox();
      onPrepared?.(result);
      return {
        clearedDraft: false,
        error: result.missing_resources ? "请检查环境资源配额后重试" : "请检查缺失的参数、密钥或配置文件后重试",
      };
    }
    return { clearedDraft: false, error: result.code || "生成部署计划未通过" };
  }
  return { clearedDraft: false, error: outcome.error };
}
