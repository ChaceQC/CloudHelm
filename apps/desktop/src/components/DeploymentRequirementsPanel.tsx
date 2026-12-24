import { useEffect, useId, useRef, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "../api";
import { shortenId } from "../lib/format";
import { PREVIEW_MODE_LABELS } from "../lib/preview";
import type { DeploymentRequirements, EngineeringRef } from "../types";
import type { Hub } from "../useHub";
import { DeploymentAnalysisPanel } from "./DeploymentAnalysisPanel";
import { IconChevronDown } from "./Icons";
import { ActionButton, Callout, ErrorNotice, IdChip } from "./Primitives";

const descriptor = { valid: "格式有效", missing: "缺失", invalid: "无效", restricted: "无法读取" };
const selection = { descriptor: "项目描述", candidate: "唯一候选文件", manual: "手动指定", draft: "手写草稿，未保存", none: "未选择" };
const imageSource = { build: "从源码构建", image: "使用镜像", missing: "未声明" };
const issueSource = { project: "项目文件", compose: "Compose", runner: "构建端 Runner", remote: "目标机" };

export function DeploymentRequirementsPanel({ hub, projectId, sourceId, importRef }: {
  hub: Hub;
  projectId: string;
  sourceId: string;
  importRef?: EngineeringRef;
}) {
  const importCommit = importRef?.revision;
  const pathsId = useId();
  const request = useRef(0);
  const [commit, setCommit] = useState("");
  const [path, setPath] = useState("");
  const [draft, setDraft] = useState("");
  const [last, setLast] = useState<{ report: DeploymentRequirements; commit: string; sequence: number }>();
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  function changeSelection(nextCommit: string, nextPath: string, nextDraft = "") {
    request.current++;
    setCommit(nextCommit);
    setPath(nextPath);
    setDraft(nextDraft);
    setError("");
    setLoading(false);
  }

  useEffect(() => {
    changeSelection("", "");
  }, [sourceId]);

  const report = last?.report;
  const sameImport = report?.operation_id === sourceId;
  const sameCommit = sameImport && commit === last?.commit;
  const current = sameCommit && last.sequence === request.current;
  const actions = hub.snapshot?.available_actions;
  const disabledReason = !sourceId ? "请先选择已登记的源码"
    : !actions?.includes("project.manage") || !actions.includes("resource.read") ? "需要项目管理和资源读取权限"
    : undefined;

  function check() {
    const sequence = ++request.current;
    setLoading(true);
    setError("");
    void hub.postRead<DeploymentRequirements>(
      objectPath(projectId, "source-imports", sourceId) + "/deployment-requirements",
      { ...(commit && { commit }), ...(path.trim() && { compose_path: path.trim() }),
        ...(draft.trim() && { compose_draft: draft }) },
    ).then(
      data => {
        if (sequence !== request.current) return;
        setLast({ report: data, commit, sequence });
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
      {sameImport && (
        <div className="ch-field">
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">检查的提交</span>
              <select className="ch-select ch-select-sm" value={commit}
                onChange={e => changeSelection(e.target.value, "")}>
                <option value="">导入时{importCommit && ` · ${shortenId(importCommit, 10)}`}</option>
                {report.registered_commits.filter(sha => sha !== importCommit).map(sha => (
                  <option key={sha} value={sha}>{shortenId(sha)}</option>
                ))}
              </select>
            </label>
            <label className="ch-field">
              <span className="ch-field-label">手动补充 Compose 相对路径</span>
              <input className="ch-input ch-input-sm ch-input-mono" list={pathsId} value={path}
                placeholder="留空自动选择" onChange={e => changeSelection(commit, e.target.value, draft)}
                onKeyDown={e => {
                  if (e.key !== "Enter") return;
                  e.preventDefault();
                  if (!loading && !disabledReason) check();
                }} />
              <datalist id={pathsId}>
                {sameCommit && report.deployment_files.filter(file => /\.ya?ml$/i.test(file)).map(file => (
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
                onChange={e => changeSelection(commit, path, e.target.value)} />
            </div>
          </details>
        </div>
      )}
      <div className="ch-btn-group">
        <ActionButton type="button" size="sm" disabled={!!disabledReason || loading}
          disabledReason={disabledReason} onClick={check}>
          {loading ? "正在检查…" : draft.trim() ? "检查草稿" : sameImport ? "重新检查" : "分析部署要求"}
        </ActionButton>
      </div>
      {error && <ErrorNotice code={error} prefix="检查部署要求失败" />}
      {report && (
        <div className="ch-card-subtle" aria-live="polite">
          <div className="ch-btn-group">
            <strong style={current ? undefined : { color: "var(--warn-fg)" }}>
              {current ? "部署要求" : "旧报告"}
            </strong>
            <IdChip label="导入" value={report.operation_id} />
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
      {importRef && !disabledReason && (
        <DeploymentAnalysisPanel key={JSON.stringify([sourceId, commit])}
          hub={hub} projectId={projectId} sourceObjectId={importRef.object_id}
          commit={commit || importRef.revision} directories={sameCommit ? report.application_dirs : []} />
      )}
    </section>
  );
}

function ReportBody({ report }: { report: DeploymentRequirements }) {
  const { application_dirs, deployment_files, dependency_files, compose_path, services, issues, suggested_descriptor } = report;
  const [copied, setCopied] = useState(false);
  const descriptorDraft = suggested_descriptor ?? {
    schema_revision: "p2-project-descriptor-r2",
    project_kind: "generic-web",
    compose_path: compose_path ?? "compose.yaml",
    preview: { mode: "none" },
    acceptance: { mode: "none" },
  };
  const descriptorJson = JSON.stringify(descriptorDraft, null, 2);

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
      {issues.length ? (
        <Callout tone="warn" title={`有 ${issues.length} 项部署问题需要处理`}>
          <div className="ch-section" style={{ maxHeight: 240, overflowY: "auto" }}>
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
                : "在仓库根目录新建或更新 cloudhelm.project.json（使用 p2-project-descriptor-r2 格式），核对后随源码提交，登记新提交后再检查。"}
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
