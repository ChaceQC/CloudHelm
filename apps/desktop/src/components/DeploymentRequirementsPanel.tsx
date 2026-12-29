import { useEffect, useId, useRef, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { shortenId } from "../lib/format";
import { PREVIEW_MODE_LABELS } from "../lib/preview";
import type {
  ConfigHint,
  ConfigRequirementScope,
  DeploymentRequirements,
  EngineeringRef,
  ServiceConfigRequirement,
  SourceRevisionView,
} from "../types";
import type { Hub } from "../useHub";
import { DeploymentAnalysisPanel } from "./DeploymentAnalysisPanel";
import { IconChevronDown } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip } from "./Primitives";

const descriptor = { valid: "格式有效", missing: "缺失", invalid: "无效", restricted: "无法读取" };
const selection = { descriptor: "项目描述", candidate: "唯一候选文件", manual: "手动指定", draft: "手写草稿，未保存", none: "未选择" };
const imageSource = { build: "从源码构建", image: "使用镜像", missing: "未声明" };
const issueSource = { project: "项目文件", compose: "Compose", runner: "构建端 Runner", remote: "目标机" };
const scopeLabels: Record<ConfigRequirementScope, string> = {
  build_arg: "编译参数",
  runtime_parameter: "运行参数",
  runtime_secret_env: "运行密钥（环境变量）",
  runtime_secret_file: "运行密钥（只读文件）",
  runtime_config_file: "托管配置文件",
};
const defaultSourceLabels: Record<ServiceConfigRequirement["default_source"], string> = {
  declared: "声明默认",
  compose_interpolation: "Compose 默认值",
  none: "无默认值",
};

function formatConstraints(item: ServiceConfigRequirement): string {
  const parts: string[] = [];
  if (item.parameter_type) parts.push(item.parameter_type);
  if (item.mode) parts.push(`权限 ${item.mode}`);
  const c = item.constraints ?? {};
  if (Array.isArray(c.allowed_values) && c.allowed_values.length) {
    parts.push(`可选: ${(c.allowed_values as string[]).join(" / ")}`);
  }
  if (Array.isArray(c.schemes) && c.schemes.length) {
    parts.push(`协议: ${(c.schemes as string[]).join("/")}`);
  }
  if (typeof c.min_value === "number" || typeof c.max_value === "number") {
    parts.push(`范围: ${c.min_value ?? "-∞"}..${c.max_value ?? "+∞"}`);
  }
  if (typeof c.min_length === "number" || typeof c.max_length === "number") {
    parts.push(`长度: ${c.min_length ?? 0}..${c.max_length ?? "∞"}`);
  }
  if (typeof c.pattern === "string" && c.pattern) {
    parts.push(`正则: ${c.pattern}`);
  }
  return parts.join(" · ") || "—";
}

export function DeploymentRequirementsPanel({
  hub,
  projectId,
  sourceRevisionId,
  revision,
  revisions = [],
  importRef,
}: {
  hub: Hub;
  projectId: string;
  sourceRevisionId: string;
  revision?: SourceRevisionView;
  revisions?: SourceRevisionView[];
  importRef?: EngineeringRef;
}) {
  const effectiveRef = importRef ?? revision?.source_ref ?? (
    revision
      ? {
          kind: "source",
          object_id: revision.repository_id,
          revision: revision.commit_sha,
          authority: "projects",
          digest: revision.file_manifest_digest,
          digest_algorithm: "sha256",
        }
      : undefined
  );
  const pathsId = useId();
  const request = useRef(0);
  const [selectedRevisionId, setSelectedRevisionId] = useState(sourceRevisionId);
  const [path, setPath] = useState("");
  const [draft, setDraft] = useState("");
  const [last, setLast] = useState<{ report: DeploymentRequirements; revisionId: string; sequence: number }>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  function changeSelection(nextRevId: string, nextPath: string, nextDraft = "") {
    request.current++;
    setSelectedRevisionId(nextRevId);
    setPath(nextPath);
    setDraft(nextDraft);
    setError("");
    setLoading(false);
  }

  useEffect(() => {
    changeSelection(sourceRevisionId, "");
  }, [sourceRevisionId]);

  const activeRevisionId = selectedRevisionId || sourceRevisionId;
  const activeRevision = revisions.find(item => item.source_revision_id === activeRevisionId) ?? revision;
  const report = last?.report;
  const sameRevision = Boolean(
    report && (report.source_revision_id === activeRevisionId || last?.revisionId === activeRevisionId),
  );
  const current = sameRevision && last?.sequence === request.current;
  const actions = hub.availableActions;
  const disabledReason = !activeRevisionId ? "请先选择已登记的源码版本"
    : !actions?.includes("project.manage") || !actions.includes("resource.read") ? "需要项目管理和资源读取权限"
    : undefined;

  function check() {
    if (!activeRevisionId) return;
    const sequence = ++request.current;
    setLoading(true);
    setError("");
    void hub.postRead<DeploymentRequirements>(
      `/api/projects/${encodeURIComponent(projectId)}/source-revisions/${encodeURIComponent(activeRevisionId)}/deployment-requirements`,
      {
        ...(activeRevision?.commit_sha ? { commit: activeRevision.commit_sha } : {}),
        ...(path.trim() ? { compose_path: path.trim() } : {}),
        ...(draft.trim() ? { compose_draft: draft } : {}),
      },
    ).then(
      data => {
        if (sequence !== request.current) return;
        setLast({ report: data, revisionId: activeRevisionId, sequence });
        setLoading(false);
      },
      reason => {
        if (sequence !== request.current) return;
        if (!sessionChanged(reason)) setError(codeOf(reason));
        setLoading(false);
      },
    );
  }

  return (
    <section className="ch-section" aria-label="部署要求" style={{ overflowWrap: "anywhere" }}>
      {activeRevisionId && (
        <div className="ch-field">
          <div className="ch-form-row">
            {revisions.length > 1 && (
              <label className="ch-field">
                <span className="ch-field-label">检查的源码版本</span>
                <select
                  className="ch-select ch-select-sm ch-input-mono"
                  value={activeRevisionId}
                  onChange={e => changeSelection(e.target.value, "")}
                >
                  {revisions.map(item => (
                    <option key={item.source_revision_id} value={item.source_revision_id}>
                      {item.commit_sha.slice(0, 8)} · {item.branch.replace(/^refs\/heads\//, "")}
                      {item.commit_summary?.subject ? ` · ${item.commit_summary.subject.slice(0, 32)}` : ""}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label className="ch-field">
              <span className="ch-field-label">手动补充 Compose 相对路径</span>
              <input className="ch-input ch-input-sm ch-input-mono" list={pathsId} value={path}
                placeholder="留空自动选择" onChange={e => changeSelection(activeRevisionId, e.target.value, draft)}
                onKeyDown={e => {
                  if (e.key !== "Enter") return;
                  e.preventDefault();
                  if (!loading && !disabledReason) check();
                }} />
              <datalist id={pathsId}>
                {sameRevision && report?.deployment_files.filter(file => /\.ya?ml$/i.test(file)).map(file => (
                  <option key={file} value={file} />
                ))}
              </datalist>
            </label>
          </div>
          <span className="ch-field-hint">路径从仓库根目录算起。</span>
          <details className="ch-disclosure">
            <summary>手写 Compose 草稿{draft.trim() && " · 本次将检查草稿"}<IconChevronDown size={14} /></summary>
            <div className="ch-disclosure-body ch-field">
              <span className="ch-field-hint">粘贴 Compose 草稿进行预检查，清空后恢复检查仓库文件。</span>
              <textarea aria-label="Compose 草稿" className="ch-textarea ch-input-mono" rows={6}
                autoComplete="off" spellCheck={false} value={draft}
                onChange={e => changeSelection(activeRevisionId, path, e.target.value)} />
            </div>
          </details>
        </div>
      )}
      <div className="ch-btn-group">
        <ActionButton type="button" size="sm" disabled={!!disabledReason || loading}
          disabledReason={disabledReason} onClick={check}>
          {loading ? "正在检查…" : draft.trim() ? "检查草稿" : sameRevision ? "重新检查" : "分析部署要求"}
        </ActionButton>
      </div>
      {error && <ErrorNotice code={error} prefix="检查部署要求失败" />}
      {report && (
        <div className="ch-card-subtle" aria-live="polite">
          <div className="ch-btn-group">
            <strong style={current ? undefined : { color: "var(--warn-fg)" }}>
              {current ? "部署要求" : "旧报告"}
            </strong>
            {report.source_revision_id && <IdChip label="源码版本" value={report.source_revision_id} />}
            <IdChip label="提交" value={report.commit} />
          </div>
          {current ? <ReportBody report={report} /> : (
            <details className="ch-disclosure">
              <summary>查看上次检查的结果<IconChevronDown size={14} /></summary>
              <div className="ch-disclosure-body"><ReportBody report={report} /></div>
            </details>
          )}
        </div>
      )}
      {effectiveRef && !disabledReason && (
        <DeploymentAnalysisPanel
          key={JSON.stringify([activeRevisionId, activeRevision?.commit_sha ?? effectiveRef.revision])}
          hub={hub}
          projectId={projectId}
          sourceObjectId={effectiveRef.object_id}
          commit={activeRevision?.commit_sha ?? effectiveRef.revision}
          directories={sameRevision && report ? report.application_dirs : []}
        />
      )}
    </section>
  );
}

function ConfigRequirementSection({
  title,
  items,
  emptyText,
}: {
  title: string;
  items: ServiceConfigRequirement[];
  emptyText?: string;
}) {
  if (items.length === 0) {
    return emptyText ? <span className="ch-muted">{emptyText}</span> : null;
  }
  return (
    <div className="ch-field" style={{ gap: 6 }}>
      <strong>{title}（{items.length}）</strong>
      <div className="ch-table-wrap">
        <table className="ch-table" aria-label={title}>
          <thead>
            <tr>
              <th>服务</th>
              <th>分类</th>
              <th>变量 / 路径</th>
              <th>来源键名</th>
              <th>必填 / 默认值</th>
              <th>类型与约束</th>
              <th>用途与声明位置</th>
            </tr>
          </thead>
          <tbody>
            {items.map((item, idx) => (
              <tr key={`${item.service}:${item.scope}:${item.name}:${item.source_name}:${idx}`}>
                <td className="ch-mono">{item.service}</td>
                <td>{scopeLabels[item.scope] ?? item.scope}</td>
                <td className="ch-mono">{item.target ?? item.name}</td>
                <td className="ch-mono">{item.source_name}</td>
                <td>
                  {item.required ? "必填" : "可选"}
                  {item.default_value !== undefined && item.default_value !== null && (
                    <span className="ch-muted">
                      {" · "}
                      <code>{item.default_value}</code>
                      {"（"}
                      {defaultSourceLabels[item.default_source] ?? item.default_source}
                      {"）"}
                    </span>
                  )}
                </td>
                <td>{formatConstraints(item)}</td>
                <td>
                  <div>{item.purpose || "—"}</div>
                  {item.declaration_location && (
                    <code className="ch-muted" style={{ fontSize: 11 }}>{item.declaration_location}</code>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function ConfigHintsSection({ hints }: { hints: ConfigHint[] }) {
  if (hints.length === 0) return null;
  return (
    <Callout tone="info" title={`发现 ${hints.length} 条环境文件配置提示（仅作参考，不含真实值）`}>
      <div className="ch-section" style={{ gap: 6 }}>
        {hints.map((hint, idx) => (
          <div key={`${hint.path}:${idx}`}>
            <div>
              <strong>{hint.source === "env_file" ? "Compose env_file" : "示例环境文件"}</strong>
              {" · "}
              <code>{hint.path}</code>
              {hint.services.length > 0 && ` · 关联服务：${hint.services.join("、")}`}
            </div>
            {hint.message && <div>{hint.message}</div>}
            {hint.keys.length > 0 && (
              <div className="ch-muted" style={{ fontSize: 12 }}>
                检测到的键名：{hint.keys.join("、")}
              </div>
            )}
          </div>
        ))}
      </div>
    </Callout>
  );
}

function ReportBody({ report }: { report: DeploymentRequirements }) {
  const {
    application_dirs, deployment_files, dependency_files, compose_path, services, issues, suggested_descriptor,
  } = report;
  const [copied, setCopied] = useState(false);
  const descriptorDraft = suggested_descriptor ?? {
    schema_revision: "project-descriptor-r2",
    project_kind: "generic-web",
    compose_path: compose_path ?? "compose.yaml",
    preview: { mode: "none" },
    acceptance: { mode: "none" },
  };
  const descriptorJson = JSON.stringify(descriptorDraft, null, 2);

  const manifest = report.config_manifest ?? [];
  const buildArgs = report.build_args?.length
    ? report.build_args
    : manifest.filter(item => item.scope === "build_arg");
  const runtimeParams = manifest.filter(item => item.scope === "runtime_parameter");
  const runtimeSecrets = manifest.filter(
    item => item.scope === "runtime_secret_env" || item.scope === "runtime_secret_file",
  );
  const runtimeFiles = manifest.filter(item => item.scope === "runtime_config_file");
  const hints = report.config_hints ?? [];

  useEffect(() => {
    setCopied(false);
  }, [descriptorJson]);

  function copyDraft() {
    void navigator.clipboard?.writeText(descriptorJson).then(() => setCopied(true), () => {});
  }

  return (
    <div className="ch-section" style={{ fontSize: "var(--text-sm)" }}>
      <div className="ch-field">
        <div>候选应用目录　{application_dirs.join("、") || "未发现"}</div>
        <div>项目描述　<code>cloudhelm.project.json</code> · {descriptor[report.descriptor_status]}</div>
        {report.preview && (
          <div>
            应用预览　{PREVIEW_MODE_LABELS[report.preview.mode]}
            {report.preview.mode !== "none" && report.preview.entry_service && report.preview.container_port && (
              <> · <code>{report.preview.entry_service}:{report.preview.container_port}</code></>
            )}
            {report.preview.mode !== "none" && (
              <> · 健康探针 <code>{report.preview.health_path}</code></>
            )}
            {report.preview.mode === "api_http" && report.preview.docs_path && (
              <> · 文档 <code>{report.preview.docs_path}</code></>
            )}
          </div>
        )}
        <div>Compose　{compose_path && <code>{compose_path} · </code>}{selection[report.selection]}</div>
      </div>
      <details className="ch-disclosure">
        <summary>
          <span>文件依据 · {deployment_files.length} 个部署文件 · {dependency_files.length} 个依赖文件</span>
          <IconChevronDown size={14} />
        </summary>
        <div className="ch-disclosure-body ch-section">
          <div>部署文件　{deployment_files.join("、") || "未发现"}</div>
          <div>依赖文件　{dependency_files.join("、") || "未发现"}</div>
          <div className="ch-btn-group">
            <IdChip label="项目" value={report.project_id} />
            <IdChip label="文件清单摘要" value={report.manifest_digest} />
            {report.compose_digest && <IdChip label="Compose 摘要" value={report.compose_digest} />}
          </div>
        </div>
      </details>
      {services.length ? (
        <div className="ch-table-wrap">
          <table className="ch-table" aria-label="Compose 服务">
            <thead><tr><th>服务</th><th>镜像来源</th><th>依赖服务</th><th>端口</th></tr></thead>
            <tbody>
              {services.map(service => (
                <tr key={service.name}>
                  <td>{service.name}</td><td>{imageSource[service.image_source]}</td>
                  <td>{service.depends_on.join("、") || "—"}</td><td>{service.ports.join("、") || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <span className="ch-muted">未识别到服务</span>}

      {(buildArgs.length > 0 || runtimeParams.length > 0 || runtimeSecrets.length > 0 || runtimeFiles.length > 0) && (
        <details className="ch-disclosure" open>
          <summary>
            <span>
              逐服务配置清单（编译参数 {buildArgs.length} · 运行参数 {runtimeParams.length} · 密钥 {runtimeSecrets.length} · 配置文件 {runtimeFiles.length}）
            </span>
            <IconChevronDown size={14} />
          </summary>
          <div className="ch-disclosure-body ch-section">
            <ConfigRequirementSection title="编译参数（构建前提供，不含密钥）" items={buildArgs} />
            <ConfigRequirementSection title="运行参数（按目标环境选值）" items={runtimeParams} />
            <ConfigRequirementSection title="运行密钥（环境变量 / 只读机密文件）" items={runtimeSecrets} />
            <ConfigRequirementSection title="托管配置文件（只读挂载）" items={runtimeFiles} />
          </div>
        </details>
      )}

      <ConfigHintsSection hints={hints} />

      {issues.length ? (
        <Callout tone="warn" title={`有 ${issues.length} 项部署问题需要处理`}>
          <div className="ch-section ch-scroll-stack" style={{ maxHeight: 240, overflowY: "auto" }}>
            {issues.map((issue, index) => (
              <div key={index}>
                <div><strong>{issueSource[issue.source]}</strong> · {issue.message}</div>
                <code>{issue.path} · {issue.field}</code>{" "}
                <span className="ch-code-tag">{issue.code}</span>
              </div>
            ))}
          </div>
        </Callout>
      ) : <span className="ch-muted">静态检查通过。</span>}
      {(report.descriptor_status !== "valid" || report.selection === "manual" || report.selection === "draft" || !!suggested_descriptor) && (
        <details className="ch-disclosure" open={!!suggested_descriptor}>
          <summary>
            {suggested_descriptor ? "查看自动探测的项目描述草稿（cloudhelm.project.json）" : "查看 cloudhelm.project.json 示例模板"}
            <IconChevronDown size={14} />
          </summary>
          <div className="ch-disclosure-body ch-section">
            <span>
              {suggested_descriptor
                ? "以下内容根据当前仓库文件自动探测生成。核对服务、端口和验收配置后，保存为仓库根目录的 cloudhelm.project.json 并提交，登记新提交后再检查。"
                : "在仓库根目录新建或更新 cloudhelm.project.json（使用 project-descriptor-r2 格式），核对后随源码提交，登记新提交后再检查。"}
            </span>
            <div className="ch-btn-group">
              <ActionButton type="button" size="sm" onClick={copyDraft}>
                {copied ? "已复制 JSON" : "复制 JSON"}
              </ActionButton>
            </div>
            <pre className="ch-pre" style={{ userSelect: "all" }}>{descriptorJson}</pre>
          </div>
        </details>
      )}
    </div>
  );
}
