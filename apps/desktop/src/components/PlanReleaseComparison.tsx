import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import type { AppNavigation } from "../lib/navigation";
import type { Deployment, DeploymentConfiguration, EnvironmentConfigFileRef } from "../types";
import type { Hub } from "../useHub";
import { ErrorNotice, IdChip, KeyValueGrid } from "./Primitives";

interface ReleaseSource {
  source_commit: string; task_id: string; build_operation_id: string;
  verification_configuration: DeploymentConfiguration;
}

export function PlanReleaseComparison({ hub, deployment, nav }: {
  hub: Hub; deployment: Deployment; nav: AppNavigation;
}) {
  const plan = deployment.plan.value;
  const [release, setRelease] = useState<ReleaseSource | null>(null);
  const [error, setError] = useState("");
  const path = objectPath(plan.project_id, "releases", plan.release_id);

  useEffect(() => {
    let active = true;
    void hub.query<{ value: ReleaseSource }>(path, () => active)
      .then(({ value }) => setRelease(value))
      .catch(reason => { if (!sessionChanged(reason)) setError(codeOf(reason)); });
    return () => { active = false; };
  }, [path]);

  if (error) return <ErrorNotice code={error} prefix="读取来源提交和验证配置失败" />;
  if (!release) return <span className="ch-muted">正在读取来源提交和验证配置…</span>;

  const before = release.verification_configuration;
  const after = plan.configuration.configuration;
  const paramAndSecretDiffs = (["parameters", "secret_refs"] as const).flatMap(group => {
    const keys = new Set([...Object.keys(before[group]), ...Object.keys(after[group])]);
    return [...keys].filter(key => before[group][key] !== after[group][key]).map(key => (
      <tr key={`${group}/${key}`}>
        <td>{group === "parameters" ? "参数" : "密钥引用"} · {key}</td>
        <td>{before[group][key] ?? "未设置"}</td>
        <td>{after[group][key] ?? "未设置"}</td>
      </tr>
    ));
  });

  const beforeFiles: Record<string, EnvironmentConfigFileRef> = before.config_files ?? {};
  const afterFiles: Record<string, EnvironmentConfigFileRef> = after.config_files ?? {};
  const formatFileRef = (ref?: EnvironmentConfigFileRef) =>
    ref ? `${ref.file_version_id} (${ref.content_sha256.slice(0, 19)}…)` : "未设置";
  const configFileDiffs = [...new Set([...Object.keys(beforeFiles), ...Object.keys(afterFiles)])]
    .filter(key =>
      beforeFiles[key]?.file_version_id !== afterFiles[key]?.file_version_id
      || beforeFiles[key]?.content_sha256 !== afterFiles[key]?.content_sha256,
    )
    .map(key => (
      <tr key={`config_files/${key}`}>
        <td>配置文件 · {key}</td>
        <td className="ch-mono">{formatFileRef(beforeFiles[key])}</td>
        <td className="ch-mono">{formatFileRef(afterFiles[key])}</td>
      </tr>
    ));
  const differences = [...paramAndSecretDiffs, ...configFileDiffs];

  return (
    <section className="ch-section">
      <h3 className="ch-section-title">来源提交与配置差异</h3>
      <KeyValueGrid items={[
        { label: "来源提交", value: <IdChip value={release.source_commit} /> },
        { label: "构建操作", value: <IdChip value={release.build_operation_id} onClick={() => nav.openOperation({
          kind: "build", ownerId: release.task_id, operationId: release.build_operation_id, autoQuery: true,
        })} /> },
        { label: "Release 验证配置", value: <IdChip value={before.config_revision_id} /> },
        { label: "本次部署配置", value: <IdChip value={after.config_revision_id} /> },
      ]} />
      {differences.length ? (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead><tr><th>变更项</th><th>验证时</th><th>本次部署</th></tr></thead>
            <tbody>{differences}</tbody>
          </table>
        </div>
      ) : <span className="ch-muted">部署参数、密钥引用和配置文件与 Release 验证时一致。</span>}
    </section>
  );
}
