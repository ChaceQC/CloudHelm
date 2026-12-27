import { useEffect, useMemo, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import { explainError } from "../lib/status";
import "../styles/deploy.css";
import type {
  EnvironmentConfigFileListView,
  EnvironmentConfigFileRef,
  EnvironmentConfigFileView,
  EnvironmentConfigPreview,
  EnvironmentListView,
  EnvironmentSecretListView,
  EnvironmentSecretView,
  EnvironmentView,
  Json,
  ReleasePage,
  ReleaseSummaryItem,
  ReleaseValidationListView,
  ReleaseValidationRecord,
  ResourceVector,
  TargetListItemView,
  TargetListView,
} from "../types";
import type { Hub } from "../useHub";
import { CreatePlanModal } from "./CreatePlanModal";
import {
  type ConfigFileSlotSpec,
  DeliveryConfigFields,
  type ParamSlotSpec,
  type SecretSlotSpec,
} from "./DeliveryConfigFields";
import {
  DeploymentResourceFields,
  meetsMinimumResources,
  resolveDefaultResources,
} from "./DeploymentResourceFields";
import { IconChevronDown, IconPackage, IconRefresh, IconRocket } from "./Icons";
import { ModalShell } from "./ModalShell";
import type { ReleaseDraft } from "./ProductCheck";
import { ActionButton, Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";
import { ReleasePreparation } from "./ReleasePreparation";

export type DeliveryCreateKind = "release" | "environment" | "configuration";

const ENV_NAME_SUGGESTIONS = ["prod", "staging", "dev", "test"] as const;

const VALIDATION_ERROR_CATALOG: Record<string, { title: string; hint: string }> = {
  validation_execution_error: {
    title: "正式验证执行出错，未能得出有效结果",
    hint: "请查看构建日志、启动命令与健康检查配置，修复问题后重新发起验证。",
  },
  validation_operation_pending: {
    title: "原发布验证仍在执行或等待核对",
    hint: "请等待原验证结束后再决定是否重试。",
  },
  validation_interrupted: {
    title: "发布验证中途中断，尚未取得完整结果",
    hint: "请核对执行节点资源与容器状态后再重新发起验证。",
  },
  verification_failed: {
    title: "正式验收检查未通过",
    hint: "请打开验收报告检查失败的命令或接口断言，修复代码后重新验收。",
  },
  verification_unusable: {
    title: "当前验收报告已不可用",
    hint: "代码或环境配置可能已变化，请基于最新构建重新执行验收。",
  },
  verification_required: {
    title: "缺少有效的正式验收报告",
    hint: "请先完成当前候选版本的正式验收再发起打包。",
  },
  final_build_failed: {
    title: "最终镜像构建失败",
    hint: "请查看构建日志中的报错并修复 Dockerfile 或依赖配置。",
  },
  final_build_unconfirmed: {
    title: "尚未确认最终构建结果",
    hint: "请等待构建完成并核对状态后再继续。",
  },
  build_project_delivery_required: {
    title: "项目描述缺少服务或入口声明",
    hint: "请在 cloudhelm.project.json 中补充 services 与 entry_service 配置。",
  },
  build_migration_chain_unsupported: {
    title: "数据库迁移链存在分支或顺序异常",
    hint: "请核对每份 Alembic 迁移脚本的 revision 与 down_revision，确保呈线性顺序。",
  },
};

function explainValidationFailure(code: string) {
  const base = explainError(code);
  if (base.title !== "操作未能完成") return base;
  const known = VALIDATION_ERROR_CATALOG[code];
  return known ? explainError({ code, message: known.title, hint: known.hint }) : base;
}

function formatTrimmed(value: number, digits = 2): string {
  return value.toFixed(digits).replace(/\.?0+$/, "");
}

function formatCapacityUnits(cap: ResourceVector): string {
  const cores = formatTrimmed(cap.cpu_millicores / 1000, 2);
  const memGib = formatTrimmed(cap.memory_mib / 1024, 2);
  const diskGib = formatTrimmed(cap.disk_bytes / (1024 * 1024 * 1024), 2);
  return `${cores} 核 / ${memGib} GiB 内存 / ${diskGib} GiB 磁盘`;
}

function heartbeatLabel(status: TargetListItemView["heartbeat_status"]): string {
  if (status === "online") return "在线";
  if (status === "stale") return "心跳过期";
  return "未上报心跳";
}

function matchGeneratedRelease(
  items: ReleaseSummaryItem[],
  draft: ReleaseDraft | null,
  createdReleaseId: string,
): ReleaseSummaryItem | null {
  if (createdReleaseId) {
    const byId = items.find(rel => rel.object_id === createdReleaseId || rel.release_id === createdReleaseId);
    if (byId) return byId;
  }
  if (!draft) return null;
  return items.find(rel => rel.validation_operation_id === draft.validation_operation_id)
    ?? items.find(
      rel => rel.build_operation_id === draft.validation.build_operation_id
        && rel.valid !== false
        && !rel.revoked_at,
    )
    ?? null;
}

export function CreateDeliveryModal({
  hub,
  initialKind = "release",
  initialBindingId,
  initialReleaseId,
  initialDeliveryId = null,
  initialTarget,
  onDeployRelease,
  onViewRelease,
  close,
}: {
  hub: Hub;
  initialKind?: DeliveryCreateKind;
  initialBindingId?: string;
  initialReleaseId?: string;
  initialDeliveryId?: string | null;
  initialTarget?: { targetId: string; installationId: string };
  onDeployRelease?: (releaseId: string) => void;
  onViewRelease?: (releaseId: string) => void;
  close: () => void;
}) {
  const project = hub.project;
  const environments = hub.environments;
  const focusedBindEnv = initialKind === "environment";

  const [kind, setKind] = useState<DeliveryCreateKind>(initialKind);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [adoptedNotice, setAdoptedNotice] = useState("");

  const [draft, setDraft] = useState<ReleaseDraft | null>(null);
  const [recentValidations, setRecentValidations] = useState<ReleaseValidationRecord[]>([]);
  const [createdReleaseId, setCreatedReleaseId] = useState("");
  const [generatedRelease, setGeneratedRelease] = useState<ReleaseSummaryItem | null>(null);
  const [checkingRelease, setCheckingRelease] = useState(false);
  const [releaseCheckTick, setReleaseCheckTick] = useState(0);
  const [showGeneratedDetails, setShowGeneratedDetails] = useState(false);
  const [deployingReleaseId, setDeployingReleaseId] = useState<string | null>(null);

  const [envId, setEnvId] = useState("");
  const [targetId, setTargetId] = useState(initialTarget?.targetId ?? "");
  const [installId, setInstallId] = useState(initialTarget?.installationId ?? "");
  const [registeredTargets, setRegisteredTargets] = useState<TargetListItemView[]>([]);
  const [envDetailsList, setEnvDetailsList] = useState<EnvironmentView[]>([]);
  const [releaseItems, setReleaseItems] = useState<ReleaseSummaryItem[]>([]);

  const [bindingId, setBindingId] = useState(initialBindingId || environments[0]?.binding_id || "");
  const [releaseId, setReleaseId] = useState(initialReleaseId || "");
  const [expectedCfgRev, setExpectedCfgRev] = useState(0);
  const [configRevId] = useState(() => `cfg-${crypto.randomUUID()}`);
  const [paramValues, setParamValues] = useState<Record<string, string>>({});
  const [secretValues, setSecretValues] = useState<Record<string, string>>({});
  const [configFileValues, setConfigFileValues] = useState<Record<string, EnvironmentConfigFileRef>>({});
  const [clearConfigFiles, setClearConfigFiles] = useState<string[]>([]);
  const [resourceDraft, setResourceDraft] = useState<ResourceVector | null>(null);
  const [reload, setReload] = useState(0);

  const [envDetail, setEnvDetail] = useState<EnvironmentView | null>(null);
  const [relDetail, setRelDetail] = useState<Json | null>(null);
  const [configPreview, setConfigPreview] = useState<EnvironmentConfigPreview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [hubSecrets, setHubSecrets] = useState<EnvironmentSecretView[]>([]);
  const [hubConfigFiles, setHubConfigFiles] = useState<EnvironmentConfigFileView[]>([]);
  const [envTouched, setEnvTouched] = useState(false);
  const [configTouched, setConfigTouched] = useState(false);

  // 拉取目标节点、环境与版本列表
  useEffect(() => {
    if (!project) return;
    let active = true;
    const projectBase = `/api/projects/${encodeURIComponent(project.project_id)}`;

    if (kind !== "release") {
      void hub.query<TargetListView>(`${projectBase}/targets`).then(data => {
        if (!active) return;
        setRegisteredTargets(data.items);
        if (!targetId && !installId && data.items.length > 0) {
          const preferred = data.items.find(t => t.heartbeat_status === "online") ?? data.items[0];
          setTargetId(preferred.target_id);
          setInstallId(preferred.installation_id);
        }
      }).catch(() => { if (active) setRegisteredTargets([]); });
    }

    if (kind === "configuration") {
      void hub.query<EnvironmentListView>(`${projectBase}/environments`).then(data => {
        if (active) setEnvDetailsList(data.items);
      }).catch(() => { if (active) setEnvDetailsList([]); });
      void hub.query<ReleasePage>(`${projectBase}/releases?limit=100`).then(data => {
        if (!active) return;
        const items = data.items ?? [];
        setReleaseItems(items);
        if (!releaseId) {
          const preferred = items.find(rel => rel.valid !== false && !rel.revoked_at) ?? items[0];
          if (preferred && items.length === 1) setReleaseId(preferred.object_id);
        }
      }).catch(() => { if (active) setReleaseItems([]); });
    }

    if (kind === "release") {
      void hub.query<ReleaseValidationListView>(`${projectBase}/release-validations`, () => active)
        .then(data => { if (active) setRecentValidations(data.items ?? []); })
        .catch(() => { if (active) setRecentValidations([]); });
    }

    return () => { active = false; };
  }, [kind, project?.project_id, reload, hub.domainRevs.releases]);

  // 发布验证通过后自动刷新并轮询检查是否已生成对应 Release
  useEffect(() => {
    if (kind !== "release" || !project || (!draft && !createdReleaseId)) {
      setGeneratedRelease(null);
      setCheckingRelease(false);
      return;
    }
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let attempts = 0;
    const projectBase = `/api/projects/${encodeURIComponent(project.project_id)}`;

    const checkOnce = async () => {
      setCheckingRelease(true);
      try {
        const data = await hub.query<ReleasePage>(`${projectBase}/releases?limit=50`, () => active);
        if (!active) return;
        const matched = matchGeneratedRelease(data.items ?? [], draft, createdReleaseId);
        if (matched) {
          setGeneratedRelease(matched);
          setCheckingRelease(false);
          void hub.refresh();
          return;
        }
        attempts += 1;
        if (attempts < 10) {
          timer = setTimeout(() => { void checkOnce(); }, 2500);
        } else {
          setCheckingRelease(false);
        }
      } catch {
        if (active) setCheckingRelease(false);
      }
    };

    void checkOnce();
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [kind, project?.project_id, draft?.validation_operation_id, createdReleaseId, releaseCheckTick, hub.domainRevs.releases]);

  useEffect(() => {
    if (kind !== "configuration" || !project || !bindingId) {
      setEnvDetail(null);
      setHubSecrets([]);
      setHubConfigFiles([]);
      return;
    }
    let active = true;
    const base = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}`;
    void hub.query<EnvironmentView>(base).then(data => {
      if (!active) return;
      setEnvDetail(data);
      if (data.config_revision != null) setExpectedCfgRev(Number(data.config_revision));
    }).catch(() => { if (active) setEnvDetail(null); });
    void hub.query<EnvironmentSecretListView>(`${base}/secrets`).then(data => {
      if (active) setHubSecrets(data.items);
    }).catch(() => { if (active) setHubSecrets([]); });
    void hub.query<EnvironmentConfigFileListView>(`${base}/config-files`).then(data => {
      if (active) setHubConfigFiles(data.items);
    }).catch(() => { if (active) setHubConfigFiles([]); });
    return () => { active = false; };
  }, [kind, project?.project_id, bindingId, reload]);

  useEffect(() => {
    setParamValues({});
    setSecretValues({});
    setConfigFileValues({});
    setClearConfigFiles([]);
    setConfigTouched(false);
    setConfigPreview(null);
    setPreviewError("");
    setAdoptedNotice("");
  }, [bindingId, releaseId]);

  useEffect(() => {
    if (kind !== "configuration" || !project || !releaseId) { setRelDetail(null); return; }
    let active = true;
    setRelDetail(null);
    void hub.query<Json>(objectPath(project.project_id, "releases", releaseId)).then(data => {
      if (active) setRelDetail(data);
    }).catch(() => { if (active) setRelDetail(null); });
    return () => { active = false; };
  }, [kind, project?.project_id, releaseId]);

  useEffect(() => {
    if (kind !== "configuration" || !project || !bindingId || !releaseId) {
      setConfigPreview(null);
      setPreviewLoading(false);
      setPreviewError("");
      return;
    }
    let active = true;
    setPreviewLoading(true);
    setPreviewError("");
    const query = new URLSearchParams({ release_id: releaseId });
    if (initialDeliveryId) query.set("delivery_id", initialDeliveryId);
    const route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/config-preview?${query.toString()}`;
    void hub.query<EnvironmentConfigPreview>(route, () => active)
      .then(data => {
        if (!active) return;
        setConfigPreview(data);
        setExpectedCfgRev(data.expected_config_revision);
      })
      .catch(reason => {
        if (!active || sessionChanged(reason)) return;
        setPreviewError(codeOf(reason));
        setConfigPreview(null);
      })
      .finally(() => { if (active) setPreviewLoading(false); });
    return () => { active = false; };
  }, [kind, project?.project_id, bindingId, releaseId, initialDeliveryId, reload]);

  useEffect(() => {
    if (!configPreview || configTouched) return;
    if (configPreview.binding_id !== bindingId || configPreview.release_id !== releaseId) return;
    const nextParams: Record<string, string> = {};
    const nextSecrets: Record<string, string> = {};
    const nextFiles: Record<string, EnvironmentConfigFileRef> = {};
    const nextCleared: string[] = [];

    for (const item of configPreview.items) {
      if (item.scope === "runtime_parameter") {
        if ((item.status === "reused" || item.status === "defaulted") && item.next_value != null) {
          nextParams[item.source_name] = item.next_value;
        }
      } else if (item.scope === "runtime_secret_env" || item.scope === "runtime_secret_file") {
        if (item.status === "reused" && item.next_value) nextSecrets[item.source_name] = item.next_value;
      } else if (item.scope === "runtime_config_file") {
        if (item.status === "reused" && item.next_value) {
          const matched = hubConfigFiles.find(f => f.file_version_id === item.next_value);
          if (matched) {
            nextFiles[item.source_name] = {
              file_version_id: matched.file_version_id,
              content_sha256: matched.content_sha256,
            };
          }
        } else if (item.status === "unmounted" && !nextCleared.includes(item.source_name)) {
          nextCleared.push(item.source_name);
        }
      }
    }

    setParamValues(nextParams);
    setSecretValues(nextSecrets);
    setConfigFileValues(nextFiles);
    setClearConfigFiles(nextCleared);
  }, [configPreview, hubConfigFiles, bindingId, releaseId, configTouched]);

  const relRuntime = ((relDetail?.value as Json | undefined)?.runtime as Json | undefined) ?? {};
  const paramContract = (relRuntime.parameter_contract as Record<string, ParamSlotSpec> | undefined) ?? {};
  const secretContract = (relRuntime.secret_reference_contract as Record<string, SecretSlotSpec> | undefined) ?? {};
  const configFileContract = (relRuntime.config_file_contract as Record<string, ConfigFileSlotSpec> | undefined) ?? {};

  const environment = envDetail?.object_id === bindingId ? envDetail : null;
  const binding = environment?.value;
  const observation = environment?.observation;
  const configTarget = registeredTargets.find(
    t => t.target_id === binding?.target_id && t.installation_id === binding?.installation_id,
  );
  const current = !!configTarget && observation?.executor_instance === configTarget.executor_instance
    && observation?.generation === configTarget.generation && environment?.observation_status === "current";

  const effectiveRecommended = configPreview?.recommended_resources ?? null;
  const effectiveMinimum = configPreview?.minimum_resources ?? null;
  const resolvedResources = useMemo(
    () => resolveDefaultResources({
      draft: resourceDraft,
      saved: configPreview?.resources ?? environment?.resources ?? null,
      recommended: effectiveRecommended,
      minimum: effectiveMinimum,
      missingResources: configPreview?.missing_resources,
    }),
    [resourceDraft, configPreview?.resources, configPreview?.missing_resources, environment?.resources, effectiveRecommended, effectiveMinimum],
  );
  const resources = resolvedResources.value;

  const selectedReleaseItem = useMemo(
    () => releaseItems.find(rel => rel.object_id === releaseId) ?? null,
    [releaseItems, releaseId],
  );
  const selectedReleaseInvalid = Boolean(
    selectedReleaseItem && (selectedReleaseItem.valid === false || selectedReleaseItem.revoked_at),
  );

  const pickedBindTarget = useMemo(
    () => registeredTargets.find(t => t.target_id === targetId && (!installId || t.installation_id === installId))
      ?? registeredTargets.find(t => t.target_id === targetId)
      ?? null,
    [registeredTargets, targetId, installId],
  );

  const failedValidations = useMemo(
    () => recentValidations.filter(item => item.state === "failed" || Boolean(item.reason_code)).slice(0, 6),
    [recentValidations],
  );

  if (!project) return null;

  if (deployingReleaseId) {
    return (
      <CreatePlanModal
        hub={hub}
        initialReleaseId={deployingReleaseId}
        close={close}
      />
    );
  }

  const handleGoDeploy = (targetReleaseId: string) => {
    if (onDeployRelease) {
      close();
      onDeployRelease(targetReleaseId);
      return;
    }
    setDeployingReleaseId(targetReleaseId);
  };

  const handleViewRelease = (targetReleaseId: string) => {
    if (onViewRelease) {
      close();
      onViewRelease(targetReleaseId);
      return;
    }
    setShowGeneratedDetails(v => !v);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    setAdoptedNotice("");
    let route = "";
    let body: Record<string, unknown> = {};
    try {
      if (kind === "release") {
        if (!draft) throw new Error("请先完成发布验证");
        route = `/api/projects/${encodeURIComponent(project.project_id)}/releases`;
        body = {
          validation_operation_id: draft.validation_operation_id,
          ...(draft.delivery_id ? { delivery_id: draft.delivery_id } : {}),
        };
      } else if (kind === "environment") {
        if (!envId.trim()) throw new Error("请填写环境名称");
        if (!targetId.trim() || !installId.trim()) throw new Error("请先选择已接入的服务器节点");
        route = `/api/projects/${encodeURIComponent(project.project_id)}/environments`;
        body = { environment_id: envId.trim(), target_id: targetId.trim(), installation_id: installId.trim() };
      } else {
        if (!bindingId || !releaseId) throw new Error("请先选择目标环境与版本");
        if (selectedReleaseInvalid) throw new Error("所选版本已失效或撤销，不能用于配置和部署");
        if (!resources) throw new Error("请填写目标环境的资源配额");
        if (effectiveMinimum && !meetsMinimumResources(resources, effectiveMinimum)) {
          throw new Error("资源配额低于当前单安装节点的固定硬上限，请调整或恢复推荐配额");
        }
        route = `/api/projects/${encodeURIComponent(project.project_id)}/environments/${encodeURIComponent(bindingId)}/configurations`;
        const cleanParams: Record<string, string> = {};
        for (const [k, v] of Object.entries(paramValues)) { if (v !== "") cleanParams[k] = v; }
        const cleanSecrets: Record<string, string> = {};
        for (const [k, v] of Object.entries(secretValues)) { if (v.trim() !== "") cleanSecrets[k] = v.trim(); }
        const cleanFiles: Record<string, EnvironmentConfigFileRef> = {};
        for (const [k, v] of Object.entries(configFileValues)) {
          if (!clearConfigFiles.includes(k) && v?.file_version_id) cleanFiles[k] = v;
        }
        body = {
          release_id: releaseId,
          expected_config_revision: expectedCfgRev,
          configuration: {
            config_revision_id: configRevId,
            parameters: cleanParams,
            secret_refs: cleanSecrets,
            config_files: cleanFiles,
          },
          resources,
          ...(initialDeliveryId ? { delivery_id: initialDeliveryId } : {}),
          ...(clearConfigFiles.length > 0 ? { clear_config_files: clearConfigFiles } : {}),
        };
      }
    } catch (reason) {
      setError(codeOf(reason));
      return;
    }

    setSubmitting(true);
    const outcome = await hub.command(route, body);
    setSubmitting(false);
    if (outcome.ok) {
      void hub.refresh();
      void hub.refreshInbox();
      if (kind === "release") {
        const res = outcome.receipt?.result as Record<string, unknown> | undefined;
        const newId = typeof res?.release_id === "string"
          ? res.release_id
          : typeof res?.object_id === "string"
            ? res.object_id
            : "";
        if (newId) {
          setCreatedReleaseId(newId);
          setReleaseCheckTick(n => n + 1);
          return;
        }
      }
      if (kind === "configuration" && initialDeliveryId) {
        setAdoptedNotice("已保存并采用配置，后端将按原交付和原 Release 续跑。");
      }
      close();
    } else if (outcome.error) {
      setError(outcome.error);
    }
  };

  const quotaBelowMinimum = Boolean(
    kind === "configuration" && effectiveMinimum && resources && !meetsMinimumResources(resources, effectiveMinimum),
  );

  const disabledReason = hub.whyCannot("project.manage")
    ?? (kind === "release" && !draft ? "请先完成发布验证" : undefined)
    ?? (kind === "environment" && (!targetId || !installId) ? "请先选择已接入的服务器节点" : undefined)
    ?? (kind === "environment" && !envId.trim() ? "请填写环境名称（如 prod 或 staging）" : undefined)
    ?? (kind === "configuration" && (!bindingId || !releaseId) ? "请先选择目标环境与版本" : undefined)
    ?? (kind === "configuration" && selectedReleaseInvalid ? "所选版本已失效或撤销，请改选有效版本" : undefined)
    ?? (kind === "configuration" && !relDetail ? "正在读取所选版本的配置要求…" : undefined)
    ?? (kind === "configuration" && !resources ? "请填写环境资源配额" : undefined)
    ?? (quotaBelowMinimum ? "资源配额低于当前单安装节点的固定硬上限，请调整或恢复推荐配额" : undefined);

  const isDirty = kind === "release"
    ? Boolean(draft && !generatedRelease)
    : kind === "environment"
      ? (envId.trim() !== "" || envTouched)
      : configTouched;

  const modalTitle = kind === "environment"
    ? "绑定新环境"
    : kind === "release"
      ? "验证并打包版本"
      : "编辑环境运行配置";

  const modalSubtitle = kind === "environment"
    ? `项目：${project.name} · 选择已接入的服务器节点并指定环境名（如 staging / prod）`
    : kind === "release"
      ? `项目：${project.name} · 验证源码与制品，确认通过后生成可部署版本`
      : `项目：${project.name} · 为所选环境和版本设置运行参数、资源配额与密钥引用（已保存配置：配置 v${expectedCfgRev}）`;

  return (
    <ModalShell
      title={modalTitle}
      titleId="ch-delivery-create-title"
      size="lg"
      asForm={!generatedRelease}
      onSubmit={generatedRelease ? undefined : handleSubmit}
      dirty={isDirty}
      busy={submitting}
      onClose={close}
      footer={requestClose => (
        kind === "release" && generatedRelease ? (
          <>
            <button type="button" className="ch-btn" onClick={close}>关闭</button>
            <button
              type="button"
              className="ch-btn"
              onClick={() => handleViewRelease(generatedRelease.object_id)}
            >
              <IconPackage size={12} />
              <span>{onViewRelease ? "查看版本" : showGeneratedDetails ? "收起版本详情" : "查看版本"}</span>
            </button>
            {environments.length > 0 && (
              <button
                type="button"
                className="ch-btn ch-btn-primary"
                onClick={() => handleGoDeploy(generatedRelease.object_id)}
              >
                <IconRocket size={12} />
                <span>去部署</span>
              </button>
            )}
          </>
        ) : (
          <>
            <button type="button" className="ch-btn" onClick={requestClose} disabled={submitting}>取消</button>
            <ActionButton
              type="submit"
              variant="primary"
              disabled={submitting || !hub.can("project.manage") || !!disabledReason}
              disabledReason={disabledReason}
            >
              {submitting
                ? "正在提交…"
                : kind === "release"
                  ? "生成可部署版本"
                  : kind === "environment"
                    ? "绑定环境"
                    : "保存并采用配置"}
            </ActionButton>
          </>
        )
      )}
    >
      <p className="ch-field-hint">{modalSubtitle}</p>

      {!focusedBindEnv && (
        <div className="ch-preset-row">
          {([
            ["environment", "绑定新环境"],
            ["release", "验证并打包版本"],
            ["configuration", "编辑运行配置"],
          ] as const).map(([k, label]) => (
            <button
              key={k}
              type="button"
              className={`ch-preset-btn ${kind === k ? "active" : ""}`}
              onClick={() => {
                if (kind !== k) {
                  setDraft(null);
                  setCreatedReleaseId("");
                  setGeneratedRelease(null);
                  setShowGeneratedDetails(false);
                }
                setKind(k);
                setError("");
              }}
            >
              {label}
            </button>
          ))}
        </div>
      )}

      {kind === "release" && (
        <div className="ch-form-stack">
          <ReleasePreparation hub={hub} setDraft={setDraft} />

          {draft && !generatedRelease && (
            <div className="ch-card-subtle ch-row-between ch-row-wrap">
              <span className="ch-field-hint">
                {checkingRelease
                  ? "发布验证已通过，正在检查是否已自动生成对应版本…"
                  : "发布验证已通过，可点击下方「生成可部署版本」立即打包，或重新检查是否已生成。"}
              </span>
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                disabled={checkingRelease}
                onClick={() => setReleaseCheckTick(n => n + 1)}
              >
                <IconRefresh size={12} />
                <span>{checkingRelease ? "检查中…" : "重新检查版本"}</span>
              </button>
            </div>
          )}

          {generatedRelease && (
            <div className="ch-stack-sm">
              <Callout
                tone="success"
                title={`发布版本已生成（#${generatedRelease.sequence_number}）`}
                action={
                  <div className="ch-btn-group">
                    <button
                      type="button"
                      className="ch-btn ch-btn-sm"
                      onClick={() => handleViewRelease(generatedRelease.object_id)}
                    >
                      {onViewRelease ? "查看版本" : showGeneratedDetails ? "收起详情" : "查看版本"}
                    </button>
                    {environments.length > 0 && (
                      <button
                        type="button"
                        className="ch-btn ch-btn-sm ch-btn-primary"
                        onClick={() => handleGoDeploy(generatedRelease.object_id)}
                      >
                        <IconRocket size={12} />
                        <span>去部署</span>
                      </button>
                    )}
                  </div>
                }
              >
                <div className="ch-stack-xs">
                  <div>
                    版本 <strong>#{generatedRelease.sequence_number}</strong>
                    {generatedRelease.task_title ? ` · ${generatedRelease.task_title}` : ""} 已完成验证并进入版本库，可直接前往部署。
                  </div>
                  <div className="ch-row ch-row-wrap">
                    <IdChip value={generatedRelease.object_id} label="版本" />
                    {generatedRelease.commit_sha && (
                      <span className="ch-code-inline">{generatedRelease.commit_sha.slice(0, 8)}</span>
                    )}
                    {generatedRelease.service_names.length > 0 && (
                      <span className="ch-muted">包含服务：{generatedRelease.service_names.join("、")}</span>
                    )}
                  </div>
                </div>
              </Callout>

              {showGeneratedDetails && (
                <div className="ch-card-subtle">
                  <KeyValueGrid
                    items={[
                      { label: "版本序号", value: `#${generatedRelease.sequence_number}` },
                      { label: "版本标识", value: <IdChip value={generatedRelease.object_id} full /> },
                      { label: "源码提交", value: generatedRelease.commit_sha ? <span className="ch-mono">{generatedRelease.commit_sha}</span> : "—" },
                      { label: "目标分支", value: generatedRelease.target_branch || "—" },
                      { label: "包含服务", value: generatedRelease.service_names.join("、") || "—" },
                      { label: "打包时间", value: <TimeText value={generatedRelease.created_at} /> },
                      ...(generatedRelease.change_summary ? [{ label: "变更说明", value: generatedRelease.change_summary }] : []),
                    ]}
                  />
                </div>
              )}
            </div>
          )}

          {failedValidations.length > 0 && (
            <details className="ch-disclosure" open={!draft && !generatedRelease}>
              <summary>
                <span>近期发布验证失败记录（{failedValidations.length}）</span>
                <IconChevronDown size={14} />
              </summary>
              <div className="ch-disclosure-body ch-stack-sm">
                {failedValidations.map(item => {
                  const notice = item.reason_code ? explainValidationFailure(item.reason_code) : null;
                  return (
                    <div key={item.operation_id} className="ch-card-subtle ch-stack-xs">
                      <div className="ch-row-between ch-row-wrap">
                        <div className="ch-row ch-row-wrap">
                          <StatusBadge value={item.state} />
                          <IdChip value={item.operation_id} label="验证" />
                          <IdChip value={item.build_operation_id} label="构建" />
                        </div>
                        <span className="ch-muted"><TimeText value={item.finished_at ?? item.updated_at} /></span>
                      </div>
                      {notice && (
                        <div className="ch-stack-xs">
                          <div className="ch-callout-title">
                            <span>{notice.title}</span>
                          </div>
                          {notice.hint && <div className="ch-field-hint">{notice.hint}</div>}
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            </details>
          )}
        </div>
      )}

      {kind === "environment" && (
        <div className="ch-form-stack">
          <label className="ch-field">
            <span className="ch-field-label">目标服务器节点</span>
            {registeredTargets.length > 0 ? (
              <select
                className="ch-select"
                value={targetId}
                required
                onChange={e => {
                  const picked = registeredTargets.find(t => t.target_id === e.target.value);
                  if (picked) {
                    setTargetId(picked.target_id);
                    setInstallId(picked.installation_id);
                    setEnvTouched(true);
                  } else {
                    setTargetId("");
                    setInstallId("");
                  }
                }}
              >
                <option value="">请选择服务器节点</option>
                {registeredTargets.map(t => (
                  <option key={`${t.target_id}-${t.installation_id}`} value={t.target_id}>
                    {t.target_id}{t.display_host ? ` (${t.display_host})` : ""} · {t.platform} · {heartbeatLabel(t.heartbeat_status)} · 已绑 {t.binding_count} 个环境
                  </option>
                ))}
              </select>
            ) : (
              <Callout tone="warn" title="还没有已接入的服务器节点">
                请先在「发布与环境 → 服务器节点」点击「接入新节点」完成 Remote Agent 安装，再回来绑定环境。
              </Callout>
            )}
            {pickedBindTarget && (
              <span className="ch-field-hint">
                节点总容量：{formatCapacityUnits(pickedBindTarget.capacity)}
                {pickedBindTarget.available_capacity
                  ? ` · 剩余可用：${formatCapacityUnits(pickedBindTarget.available_capacity)}`
                  : ""}
              </span>
            )}
          </label>

          {pickedBindTarget && pickedBindTarget.heartbeat_status === "never_observed" && (
            <Callout tone="warn" title="所选节点尚未上报心跳">
              节点「{pickedBindTarget.target_id}」刚完成接入，还没有收到首次心跳。现在可以先完成环境绑定，待节点上线后再预检和部署。
            </Callout>
          )}
          {pickedBindTarget && pickedBindTarget.heartbeat_status === "stale" && (
            <Callout tone="warn" title="所选节点心跳过期，可能已离线">
              节点「{pickedBindTarget.target_id}」最近一次心跳已过期，请核对目标机 Remote Agent 服务和网络连接。
            </Callout>
          )}

          <div className="ch-field">
            <span className="ch-field-label">环境名称</span>
            <input
              className="ch-input ch-input-mono"
              value={envId}
              onChange={e => setEnvId(e.target.value)}
              required
              maxLength={160}
              placeholder="例如 prod / staging / test"
            />
            <div className="ch-slot-chips">
              <span className="ch-muted">常用名称：</span>
              {ENV_NAME_SUGGESTIONS.map(name => (
                <button
                  key={name}
                  type="button"
                  className={`ch-slot-chip ${envId.trim() === name ? "active" : ""}`}
                  onClick={() => setEnvId(name)}
                >
                  {name}
                </button>
              ))}
            </div>
            <span className="ch-field-hint">
              绑定后会在发布列表以「{envId.trim() || "环境名"} · {targetId || "节点名"}」展示，同一环境名创建后不可改绑其他节点。
            </span>
          </div>
        </div>
      )}

      {kind === "configuration" && (
        <div className="ch-form-stack">
          <DeliveryConfigFields
            hub={hub}
            projectId={project.project_id}
            environments={environments}
            envDetails={envDetailsList}
            releaseItems={releaseItems}
            selectedTarget={configTarget ?? null}
            bindingId={bindingId}
            setBindingId={v => { setBindingId(v); setResourceDraft(null); }}
            releaseId={releaseId}
            setReleaseId={v => { setReleaseId(v); }}
            envDetail={environment}
            preview={configPreview}
            previewLoading={previewLoading}
            previewError={previewError}
            paramContract={paramContract}
            secretContract={secretContract}
            configFileContract={configFileContract}
            hubSecrets={hubSecrets}
            hubConfigFiles={hubConfigFiles}
            paramValues={paramValues}
            setParamValues={next => { setParamValues(next); setConfigTouched(true); }}
            secretValues={secretValues}
            setSecretValues={next => { setSecretValues(next); setConfigTouched(true); }}
            configFileValues={configFileValues}
            setConfigFileValues={next => { setConfigFileValues(next); setConfigTouched(true); }}
            clearConfigFiles={clearConfigFiles}
            setClearConfigFiles={next => { setClearConfigFiles(next); setConfigTouched(true); }}
            resources={resources}
            setResources={next => { setResourceDraft(next); setConfigTouched(true); }}
            current={current}
            refresh={() => setReload(n => n + 1)}
            onInputsCreated={() => { setReload(n => n + 1); setConfigTouched(true); }}
            hideResources
          />

          <DeploymentResourceFields
            value={resources}
            onChange={next => { setResourceDraft(next); setConfigTouched(true); }}
            availableCapacity={configPreview?.available_capacity ?? environment?.available_capacity ?? null}
            recommendedResources={effectiveRecommended}
            minimumResources={effectiveMinimum}
            isUsingRecommendedDefault={resolvedResources.usingRecommended}
            disabled={submitting}
          />
        </div>
      )}

      {adoptedNotice && <Callout tone="success">{adoptedNotice}</Callout>}
      {error && <ErrorNotice code={error} prefix="提交未完成" />}
    </ModalShell>
  );
}
