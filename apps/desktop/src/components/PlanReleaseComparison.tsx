import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import type { AppNavigation } from "../lib/navigation";
import type { Deployment, DeploymentConfiguration, EnvironmentConfigFileRef } from "../types";
import type { Hub } from "../useHub";
import { ErrorNotice, IdChip, KeyValueGrid } from "./Primitives";

interface ReleaseSource {
  source_commit: string;
  task_id?: string | null;
  source_revision_id?: string | null;
  build_operation_id: string;
  validation_operation_id?: string | null;
}

interface EnvConfigRevisionObject {
  value: {
    configuration: DeploymentConfiguration;
  };
}

export function PlanReleaseComparison({ hub, deployment, nav }: {
  hub: Hub; deployment: Deployment; nav: AppNavigation;
}) {
  const plan = deployment.plan.value;
  const liveConfigId = plan.expected_state.config_revision_id ?? null;
  const [release, setRelease] = useState<ReleaseSource | null>(null);
  const [liveConfig, setLiveConfig] = useState<DeploymentConfiguration | null>(null);
  const [liveConfigLoaded, setLiveConfigLoaded] = useState(false);
  const [error, setError] = useState("");
  const releasePath = objectPath(plan.project_id, "releases", plan.release_id);
  const liveConfigPath = liveConfigId
    ? objectPath(plan.project_id, "environment-configurations", liveConfigId)
    : "";

  useEffect(() => {
    let active = true;
    setError("");
    setRelease(null);
    setLiveConfig(null);
    setLiveConfigLoaded(!liveConfigPath);
    void hub.query<{ value: ReleaseSource }>(releasePath, () => active)
      .then(({ value }) => { if (active) setRelease(value); })
      .catch(reason => { if (active && !sessionChanged(reason)) setError(codeOf(reason)); });
    if (liveConfigPath) {
      void hub.query<EnvConfigRevisionObject>(liveConfigPath, () => active)
        .then(data => { if (active) setLiveConfig(data.value?.configuration ?? null); })
        .catch(() => { if (active) setLiveConfig(null); })
        .finally(() => { if (active) setLiveConfigLoaded(true); });
    }
    return () => { active = false; };
  }, [releasePath, liveConfigPath]);

  if (error) return <ErrorNotice code={error} prefix="读取版本来源与线上配置失败" />;
  if (!release || !liveConfigLoaded) return <span className="ch-muted">正在读取版本来源与线上配置对比…</span>;

  const after = plan.configuration.configuration;
  const formatFileRef = (ref?: EnvironmentConfigFileRef) =>
    ref ? `${ref.file_version_id} (${ref.content_sha256.slice(0, 19)}…)` : "未设置";

  const before = liveConfig;
  const paramAndSecretRows = (["parameters", "secret_refs"] as const).flatMap(group => {
    const beforeMap = before?.[group] ?? {};
    const afterMap = after[group] ?? {};
    const keys = [...new Set([...Object.keys(beforeMap), ...Object.keys(afterMap)])].sort();
    const relevant = before
      ? keys.filter(key => beforeMap[key] !== afterMap[key])
      : keys;
    return relevant.map(key => (
      <tr key={`${group}/${key}`}>
        <td>{group === "parameters" ? "参数" : "密钥引用"} · <span className="ch-mono">{key}</span></td>
        <td className="ch-mono">{before ? (beforeMap[key] ?? "未设置") : "首次部署"}</td>
        <td className="ch-mono">{afterMap[key] ?? "未设置"}</td>
      </tr>
    ));
  });

  const beforeFiles: Record<string, EnvironmentConfigFileRef> = before?.config_files ?? {};
  const afterFiles: Record<string, EnvironmentConfigFileRef> = after.config_files ?? {};
  const fileKeys = [...new Set([...Object.keys(beforeFiles), ...Object.keys(afterFiles)])].sort();
  const configFileRows = (before
    ? fileKeys.filter(key =>
      beforeFiles[key]?.file_version_id !== afterFiles[key]?.file_version_id
      || beforeFiles[key]?.content_sha256 !== afterFiles[key]?.content_sha256,
    )
    : fileKeys
  ).map(key => (
    <tr key={`config_files/${key}`}>
      <td>配置文件 · <span className="ch-mono">{key}</span></td>
      <td className="ch-mono">{before ? formatFileRef(beforeFiles[key]) : "首次部署"}</td>
      <td className="ch-mono">{formatFileRef(afterFiles[key])}</td>
    </tr>
  ));

  const rows = [...paramAndSecretRows, ...configFileRows];

  return (
    <section className="ch-section">
      <h3 className="ch-section-title">版本来源与线上配置对比</h3>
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
        {
          label: "当前线上配置",
          value: liveConfigId ? <IdChip value={liveConfigId} /> : <span className="ch-muted">无（首次部署）</span>,
        },
        { label: "本次部署配置", value: <IdChip value={after.config_revision_id} /> },
      ]} />
      {rows.length > 0 ? (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>配置项</th>
                <th>{before ? "当前线上" : "部署前"}</th>
                <th>本次部署</th>
              </tr>
            </thead>
            <tbody>{rows}</tbody>
          </table>
        </div>
      ) : (
        <span className="ch-muted">
          {before
            ? "本次部署的参数、密钥引用和配置文件与当前线上配置完全一致。"
            : "本次部署未声明额外运行参数、密钥或配置文件。"}
        </span>
      )}
    </section>
  );
}
