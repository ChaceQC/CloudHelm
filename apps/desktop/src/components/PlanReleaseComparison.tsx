import { useEffect, useMemo, useState, type ReactNode } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import type { AppNavigation } from "../lib/navigation";
import type {
  Deployment,
  DeploymentConfiguration,
  EnvironmentConfigFileRef,
  EnvironmentView,
  Json,
} from "../types";
import type { Hub } from "../useHub";
import { Callout, ErrorNotice, IdChip, KeyValueGrid, StatusBadge } from "./Primitives";

interface ReleaseSource {
  source_commit: string;
  task_id?: string | null;
  source_revision_id?: string | null;
  build_operation_id: string;
  validation_operation_id?: string | null;
  runtime?: {
    services?: Record<string, Json>;
    parameter_contract?: Record<string, { services?: string[] }>;
    secret_reference_contract?: Record<string, { services?: string[] }>;
    config_file_contract?: Record<string, { services?: string[] }>;
  };
}

interface EnvConfigRevisionObject {
  value: {
    configuration: DeploymentConfiguration;
  };
}

interface ServiceBaselineRow {
  service: string;
  releaseId: string | null;
  configRevisionId: string | null;
  operationId: string | null;
  retained: boolean;
  existed: boolean;
}

function formatFileRef(ref?: EnvironmentConfigFileRef): string {
  return ref ? `${ref.file_version_id} (${ref.content_sha256.slice(0, 19)}…)` : "未设置";
}

export function PlanReleaseComparison({ hub, deployment, nav }: {
  hub: Hub; deployment: Deployment; nav: AppNavigation;
}) {
  const plan = deployment.plan.value;
  const bindingId = plan.binding.binding_id;
  const [release, setRelease] = useState<ReleaseSource | null>(null);
  const [envDetail, setEnvDetail] = useState<EnvironmentView | null>(null);
  const [envLoaded, setEnvLoaded] = useState(false);
  const [beforeConfigs, setBeforeConfigs] = useState<Record<string, DeploymentConfiguration>>({});
  const [configsLoaded, setConfigsLoaded] = useState(false);
  const [error, setError] = useState("");

  const releasePath = objectPath(plan.project_id, "releases", plan.release_id);
  const envPath = objectPath(plan.project_id, "environments", bindingId);

  useEffect(() => {
    let active = true;
    setError("");
    setRelease(null);
    setEnvDetail(null);
    setEnvLoaded(false);
    void hub.query<{ value: ReleaseSource }>(releasePath, () => active)
      .then(({ value }) => { if (active) setRelease(value); })
      .catch(reason => { if (active && !sessionChanged(reason)) setError(codeOf(reason)); });
    void hub.query<EnvironmentView>(envPath, () => active)
      .then(data => { if (active) setEnvDetail(data); })
      .catch(() => { if (active) setEnvDetail(null); })
      .finally(() => { if (active) setEnvLoaded(true); });
    return () => { active = false; };
  }, [releasePath, envPath]);

  const downtimeServices = useMemo(
    () => new Set(plan.step_inputs?.service_update?.downtime_services ?? []),
    [plan.step_inputs?.service_update?.downtime_services],
  );

  // 按每个服务上次确认的线上状态汇总对比起点，兼容混合版本和按计划保留的旧容器。
  const serviceBaselines = useMemo<ServiceBaselineRow[]>(() => {
    const expectedServices = plan.expected_state.services ?? {};
    const runtimeServices = envDetail?.runtime?.services ?? {};
    const plannedServiceNames = Object.keys((plan.normalized_spec?.services as Record<string, Json> | undefined) ?? {});
    const allServices = [...new Set([
      ...plannedServiceNames,
      ...Object.keys(expectedServices),
      ...Object.keys(runtimeServices),
    ])].sort();

    return allServices.map(service => {
      const expected = expectedServices[service];
      const runtimeSvc = runtimeServices[service];
      const existed = Boolean(expected) || Boolean(runtimeSvc && runtimeSvc.state !== "missing");
      const releaseId = expected?.release_id
        ?? runtimeSvc?.origin_release_id
        ?? (existed ? (plan.expected_state.release_id ?? envDetail?.runtime?.confirmed_release_id ?? null) : null);
      const configRevisionId = expected?.config_revision_id
        ?? runtimeSvc?.origin_config_revision_id
        ?? (existed ? (plan.expected_state.config_revision_id ?? envDetail?.runtime?.confirmed_config_revision_id ?? null) : null);
      const operationId = expected?.operation_id ?? runtimeSvc?.origin_operation_id ?? null;
      const retained = existed && !downtimeServices.has(service) && plannedServiceNames.includes(service);
      return {
        service,
        releaseId,
        configRevisionId,
        operationId,
        retained,
        existed,
      };
    });
  }, [plan.expected_state, plan.normalized_spec, envDetail, downtimeServices]);

  const uniqueBeforeConfigIds = useMemo(() => {
    const ids = new Set<string>();
    if (plan.expected_state.config_revision_id) {
      ids.add(plan.expected_state.config_revision_id);
    }
    for (const row of serviceBaselines) {
      if (row.configRevisionId) ids.add(row.configRevisionId);
    }
    return [...ids].sort();
  }, [plan.expected_state.config_revision_id, serviceBaselines]);

  const beforeConfigKey = uniqueBeforeConfigIds.join("\u0000");

  useEffect(() => {
    if (!envLoaded) return;
    if (uniqueBeforeConfigIds.length === 0) {
      setBeforeConfigs({});
      setConfigsLoaded(true);
      return;
    }
    let active = true;
    setConfigsLoaded(false);
    void Promise.all(
      uniqueBeforeConfigIds.map(async id => {
        try {
          const data = await hub.query<EnvConfigRevisionObject>(
            objectPath(plan.project_id, "environment-configurations", id),
            () => active,
          );
          return [id, data.value?.configuration ?? null] as const;
        } catch {
          return [id, null] as const;
        }
      }),
    ).then(entries => {
      if (!active) return;
      const map: Record<string, DeploymentConfiguration> = {};
      for (const [id, cfg] of entries) {
        if (cfg) map[id] = cfg;
      }
      setBeforeConfigs(map);
      setConfigsLoaded(true);
    });
    return () => { active = false; };
  }, [plan.project_id, envLoaded, beforeConfigKey]);

  if (error) return <ErrorNotice code={error} prefix="读取版本来源与线上配置失败" />;
  if (!release || !envLoaded || !configsLoaded) {
    return <span className="ch-muted">正在读取版本来源与逐服务线上配置对比…</span>;
  }

  const after = plan.configuration.configuration;
  const existingServices = serviceBaselines.filter(row => row.existed);
  const hasExistingServices = existingServices.length > 0;
  const distinctLiveReleaseIds = [...new Set(existingServices.map(row => row.releaseId).filter(Boolean))];
  const distinctLiveConfigIds = [...new Set(existingServices.map(row => row.configRevisionId).filter(Boolean))];
  const isMixedBaseline = distinctLiveReleaseIds.length > 1
    || distinctLiveConfigIds.length > 1
    || envDetail?.runtime?.version_status === "mixed";
  const hasUnverifiedBaseline = hasExistingServices && uniqueBeforeConfigIds.length === 0;
  const isFirstDeploy = !hasExistingServices && uniqueBeforeConfigIds.length === 0;

  const serviceConfigMap = new Map<string, DeploymentConfiguration | null>();
  for (const row of serviceBaselines) {
    serviceConfigMap.set(row.service, row.configRevisionId ? (beforeConfigs[row.configRevisionId] ?? null) : null);
  }
  const singleBeforeConfig = !isMixedBaseline && uniqueBeforeConfigIds.length === 1
    ? (beforeConfigs[uniqueBeforeConfigIds[0]] ?? null)
    : null;

  const paramContract = release.runtime?.parameter_contract ?? {};
  const secretContract = release.runtime?.secret_reference_contract ?? {};
  const configFileContract = release.runtime?.config_file_contract ?? {};

  const resolveBeforeValuesForKey = (
    group: "parameters" | "secret_refs" | "config_files",
    key: string,
    ownerServices: string[],
  ): { display: string; changed: boolean } => {
    const afterVal = group === "config_files"
      ? formatFileRef(after.config_files?.[key])
      : (after[group]?.[key] ?? "未设置");

    if (isFirstDeploy) {
      return { display: "首次部署", changed: true };
    }
    if (singleBeforeConfig) {
      const prevVal = group === "config_files"
        ? formatFileRef(singleBeforeConfig.config_files?.[key])
        : (singleBeforeConfig[group]?.[key] ?? "未设置");
      return { display: prevVal, changed: prevVal !== afterVal };
    }
    const targets = ownerServices.length > 0
      ? ownerServices
      : existingServices.map(s => s.service);
    if (targets.length === 0) {
      return { display: hasUnverifiedBaseline ? "待核对（缺少配置记录）" : "未设置", changed: true };
    }

    const perServiceValues: { service: string; value: string; retained: boolean }[] = [];
    for (const svcName of targets) {
      const row = serviceBaselines.find(s => s.service === svcName);
      if (!row?.existed) {
        perServiceValues.push({ service: svcName, value: "新增服务", retained: false });
        continue;
      }
      const cfg = serviceConfigMap.get(svcName);
      if (!cfg) {
        perServiceValues.push({ service: svcName, value: "待核对", retained: row.retained });
        continue;
      }
      const val = group === "config_files"
        ? formatFileRef(cfg.config_files?.[key])
        : (cfg[group]?.[key] ?? "未设置");
      perServiceValues.push({ service: svcName, value: val, retained: row.retained });
    }

    const uniqueVals = [...new Set(perServiceValues.map(v => v.value))];
    const display = uniqueVals.length === 1
      ? uniqueVals[0]
      : perServiceValues.map(v => `${v.service}: ${v.value}`).join(" / ");
    const changed = perServiceValues.some(v => !v.retained && v.value !== afterVal);
    return { display, changed };
  };

  const allBeforeConfigs = Object.values(beforeConfigs);
  const collectKeys = (group: "parameters" | "secret_refs" | "config_files") => {
    const keys = new Set<string>(Object.keys(after[group] ?? {}));
    for (const cfg of allBeforeConfigs) {
      for (const k of Object.keys(cfg[group] ?? {})) keys.add(k);
    }
    return [...keys].sort();
  };

  const diffRows: ReactNode[] = [];

  for (const group of ["parameters", "secret_refs"] as const) {
    const contract = group === "parameters" ? paramContract : secretContract;
    for (const key of collectKeys(group)) {
      const owners = contract[key]?.services ?? [];
      const { display, changed } = resolveBeforeValuesForKey(group, key, owners);
      if (!changed && !isFirstDeploy) continue;
      const allOwnersRetained = owners.length > 0 && owners.every(
        svc => serviceBaselines.find(r => r.service === svc)?.retained,
      );
      diffRows.push(
        <tr key={`${group}/${key}`}>
          <td>
            {group === "parameters" ? "参数" : "密钥引用"} · <span className="ch-mono">{key}</span>
            {owners.length > 0 && (
              <div className="ch-muted" style={{ fontSize: 11 }}>{owners.join("、")}</div>
            )}
          </td>
          <td className="ch-mono">{display}</td>
          <td className="ch-mono">
            {after[group]?.[key] ?? "未设置"}
            {allOwnersRetained && <span className="ch-code-tag" style={{ marginLeft: 6 }}>保留旧容器</span>}
          </td>
        </tr>,
      );
    }
  }

  for (const key of collectKeys("config_files")) {
    const owners = configFileContract[key]?.services ?? [];
    const { display, changed } = resolveBeforeValuesForKey("config_files", key, owners);
    if (!changed && !isFirstDeploy) continue;
    diffRows.push(
      <tr key={`config_files/${key}`}>
        <td>
          配置文件 · <span className="ch-mono">{key}</span>
          {owners.length > 0 && (
            <div className="ch-muted" style={{ fontSize: 11 }}>{owners.join("、")}</div>
          )}
        </td>
        <td className="ch-mono">{display}</td>
        <td className="ch-mono">{formatFileRef(after.config_files?.[key])}</td>
      </tr>,
    );
  }

  const baselineConfigSummary = isFirstDeploy ? (
    <span className="ch-muted">无（首次部署）</span>
  ) : hasUnverifiedBaseline ? (
    <span className="ch-muted">待核对（线上已有服务，缺少配置修订记录）</span>
  ) : uniqueBeforeConfigIds.length === 1 ? (
    <IdChip value={uniqueBeforeConfigIds[0]} onClick={() => nav.openObject(uniqueBeforeConfigIds[0])} />
  ) : (
    <span style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
      <StatusBadge value="mixed" label={`混合配置（${uniqueBeforeConfigIds.length} 个修订）`} />
      {uniqueBeforeConfigIds.map(id => (
        <IdChip key={id} value={id} onClick={() => nav.openObject(id)} />
      ))}
    </span>
  );

  return (
    <section className="ch-section">
      <h3 className="ch-section-title">版本来源与逐服务线上配置对比</h3>

      {isMixedBaseline && (
        <Callout tone="info" title="当前线上为混合版本或局部配置状态">
          下方按各服务上次确认的线上配置分别对比，并标出按计划保留不重启的旧容器，不会将混合态误判为首次部署。
        </Callout>
      )}

      <KeyValueGrid items={[
        { label: "来源提交", value: <IdChip value={release.source_commit} /> },
        ...(release.source_revision_id ? [{ label: "源码版本", value: <IdChip value={release.source_revision_id} /> }] : []),
        {
          label: "来源任务",
          value: release.task_id
            ? <IdChip value={release.task_id} onClick={() => nav.openTask(release.task_id!)} />
            : <span className="ch-muted">无（直接源码发布）</span>,
        },
        {
          label: "构建操作",
          value: (
            <IdChip
              value={release.build_operation_id}
              onClick={() => nav.openOperation({
                kind: "build",
                ownerId: release.task_id ?? undefined,
                operationId: release.build_operation_id,
                autoQuery: true,
              })}
            />
          ),
        },
        ...(release.validation_operation_id ? [{
          label: "发布验证",
          value: (
            <IdChip
              value={release.validation_operation_id}
              onClick={() => nav.openOperation({
                kind: "release_check",
                operationId: release.validation_operation_id!,
                autoQuery: true,
              })}
            />
          ),
        }] : []),
        { label: "上次确认线上配置", value: baselineConfigSummary },
        { label: "本次部署配置", value: <IdChip value={after.config_revision_id} onClick={() => nav.openObject(after.config_revision_id)} /> },
      ]} />

      {hasExistingServices && (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>服务</th>
                <th>线上来源 Release</th>
                <th>线上配置修订</th>
                <th>本次变更方式</th>
              </tr>
            </thead>
            <tbody>
              {serviceBaselines.map(row => (
                <tr key={row.service}>
                  <td className="ch-mono" style={{ fontWeight: 600 }}>{row.service}</td>
                  <td>
                    {row.releaseId
                      ? <IdChip value={row.releaseId} onClick={() => nav.openRelease(row.releaseId!)} />
                      : <span className="ch-muted">{row.existed ? "待核对" : "新增服务"}</span>}
                  </td>
                  <td>
                    {row.configRevisionId
                      ? <IdChip value={row.configRevisionId} onClick={() => nav.openObject(row.configRevisionId!)} />
                      : <span className="ch-muted">{row.existed ? "待核对" : "新增服务"}</span>}
                  </td>
                  <td>
                    {row.retained ? (
                      <StatusBadge value="retained" label="按计划保留旧容器（不重启）" />
                    ) : row.existed ? (
                      <StatusBadge value="info" label="更新为本次版本与配置" />
                    ) : (
                      <StatusBadge value="ready" label="首次启动" />
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {diffRows.length > 0 ? (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>配置项</th>
                <th>{isFirstDeploy ? "部署前" : "上次确认线上"}</th>
                <th>本次部署</th>
              </tr>
            </thead>
            <tbody>{diffRows}</tbody>
          </table>
        </div>
      ) : (
        <span className="ch-muted">
          {!isFirstDeploy
            ? "本次部署的参数、密钥引用和配置文件与各服务上次确认的线上配置一致。"
            : "本次部署未声明额外运行参数、密钥或配置文件。"}
        </span>
      )}
    </section>
  );
}
