import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import { IconPlus, IconRefresh } from "./Icons";
import { ActionButton, Callout, ErrorNotice, StatusBadge } from "./Primitives";
import { DeploymentRequirementsPanel } from "./DeploymentRequirementsPanel";
import { shortenId } from "../lib/format";
import type { SourceImportListView, SourceImportView } from "../types";
import type { Hub } from "../useHub";

export function SourceImportSelector({
  hub,
  projectId,
  projectRevision,
  sourceId,
  onChangeSourceId,
}: {
  hub: Hub;
  projectId: string;
  projectRevision: number;
  sourceId: string;
  onChangeSourceId: (value: string, selected?: SourceImportView) => void;
}) {
  const [imports, setImports] = useState<SourceImportView[]>();
  const [loading, setLoading] = useState(false);
  const [listError, setListError] = useState("");
  const [manualInput, setManualInput] = useState(false);

  const [importOpen, setImportOpen] = useState(false);
  const [importKind, setImportKind] = useState<"reference" | "git">("reference");
  const [repoUrl, setRepoUrl] = useState("");
  const [gitRef, setGitRef] = useState("main");
  const [importing, setImporting] = useState(false);
  const [importError, setImportError] = useState("");

  const loadImports = (silent = false) => {
    if (!hub.generation || !projectId) return;
    if (!silent) setLoading(true);
    setListError("");
    void hub.query<SourceImportListView>(
      `/api/projects/${encodeURIComponent(projectId)}/source-imports`,
    ).then(
      data => {
        setImports(data.items);
        setLoading(false);
      },
      reason => {
        setLoading(false);
        if (!sessionChanged(reason)) {
          setListError(codeOf(reason));
          setImports([]);
        }
      },
    );
  };

  useEffect(() => {
    loadImports();
  }, [projectId, hub.generation]);

  const pendingItems = imports?.filter(item => item.state === "accepted") ?? [];
  const hasPendingImport = pendingItems.length > 0;
  useEffect(() => {
    if (!hasPendingImport) return;
    const id = setInterval(() => loadImports(true), 3000);
    return () => clearInterval(id);
  }, [hasPendingImport, projectId, hub.generation]);

  const registeredItems = imports?.filter(item => item.state === "registered") ?? [];
  const failedItems = imports?.filter(item => item.state === "failed") ?? [];
  const lookup = (id: string) => registeredItems.find(item => item.operation_id === id.trim());
  const selected = lookup(sourceId);

  useEffect(() => {
    if (!imports) return;
    const item = sourceId ? selected : registeredItems[0];
    onChangeSourceId(sourceId || item?.operation_id || "", item);
  }, [imports]);

  const handleImport = async (kind = importKind) => {
    setImportError("");
    setImporting(true);
    const route = kind === "reference"
      ? `/api/projects/${encodeURIComponent(projectId)}/source-imports`
      : `/api/projects/${encodeURIComponent(projectId)}/git-source-imports`;
    const body = kind === "reference"
      ? {
          expected_project_revision: projectRevision,
          reference_revision: "p0-reference-input-set-r1",
        }
      : {
          expected_project_revision: projectRevision,
          repository_url: repoUrl.trim(),
          git_ref: gitRef.trim() || "main",
        };
    const outcome = await hub.command(route, body);
    setImporting(false);
    if (outcome.ok) {
      setImportOpen(false);
      setRepoUrl("");
      loadImports();
    } else if (outcome.error) {
      setImportError(outcome.error);
    }
  };

  const importDisabledReason = hub.whyCannot("project.manage") ?? hub.whyCannot("resource.read");

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      <div className="ch-field">
        <div className="ch-field-label">
          <span>已登记源码</span>
          <div style={{ display: "flex", gap: 6 }}>
            <button type="button" className="ch-preset-btn" onClick={() => setManualInput(v => !v)}>
              {manualInput ? "切回下拉选择" : "手动输入 ID"}
            </button>
            <button type="button" className="ch-preset-btn" disabled={loading} onClick={() => loadImports()}>
              <IconRefresh size={11} />
              <span>{loading ? "刷新中…" : "刷新"}</span>
            </button>
            <button type="button" className="ch-preset-btn active" onClick={() => { setImportOpen(v => !v); setImportError(""); }}>
              <IconPlus size={11} />
              <span>{importOpen ? "收起导入" : "一键导入源码"}</span>
            </button>
          </div>
        </div>

        {!manualInput && registeredItems.length > 0 ? (
          <select
            className="ch-select ch-input-mono"
            value={sourceId}
            onChange={e => onChangeSourceId(e.target.value, lookup(e.target.value))}
            required
          >
            <option value="">请选择已登记的源码导入…</option>
            {registeredItems.map(item => {
              const sha = item.registration?.source_ref.revision;
              return (
                <option key={item.operation_id} value={item.operation_id}>
                  {item.source_kind === "git_url" ? "外部 Git" : "内置便签"} · {shortenId(item.operation_id, 18, 6)} ·{" "}
                  {item.source.source_id} (r{item.source.source_revision}
                  {sha ? ` · ${sha.slice(0, 8)}` : ""})
                </option>
              );
            })}
          </select>
        ) : (
          <input
            className="ch-input ch-input-mono"
            value={sourceId}
            onChange={e => onChangeSourceId(e.target.value, lookup(e.target.value))}
            required
            maxLength={160}
            placeholder={registeredItems.length === 0 ? "当前尚无已登记源码，请点击右上方「一键导入源码」" : "例如 source-import-..."}
          />
        )}
      </div>

      {listError && <ErrorNotice code={listError} prefix="查询源码导入列表失败" />}
      {imports && !listError && !registeredItems.length && !hasPendingImport && !importOpen && (
        <Callout tone="warn" title="当前项目还没有导入代码仓库" action={
          <ActionButton type="button" size="sm" variant="primary"
            disabled={importing || !!importDisabledReason} disabledReason={importDisabledReason}
            onClick={() => void handleImport("reference")}>
            {importing ? "导入中…" : "导入内置示例源码"}
          </ActionButton>
        }>
          也可以点击「一键导入源码」添加自己的 Git 仓库。登记完成后即可开始开发。
        </Callout>
      )}
      {manualInput && sourceId && !selected && (
        <span className="ch-field-hint">未找到匹配的已登记源码，请核对导入 ID 或刷新列表。</span>
      )}

      <DeploymentRequirementsPanel
        key={JSON.stringify([hub.generation, projectId])}
        hub={hub}
        projectId={projectId}
        sourceId={sourceId.trim()}
        importRef={selected?.registration?.source_ref}
      />

      {hasPendingImport && (
        <Callout tone="info" title={`有 ${pendingItems.length} 项源码导入正在等待后台 Worker 完成登记（自动轮询中）`}>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 4 }}>
            {pendingItems.map(item => (
              <span key={item.operation_id} style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
                <StatusBadge value="accepted" label="导入中" />
                <span className="ch-code-tag">{shortenId(item.operation_id, 14, 6)}</span>
              </span>
            ))}
          </div>
        </Callout>
      )}
      {failedItems.map(item => (
        <ErrorNotice key={item.operation_id} tone="warn" code={item.code}
          prefix={`导入 ${shortenId(item.operation_id, 14, 6)}`} />
      ))}

      {importOpen && (
        <div className="ch-card-subtle" style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <div className="ch-preset-row">
            <button
              type="button"
              className={`ch-preset-btn ${importKind === "reference" ? "active" : ""}`}
              onClick={() => setImportKind("reference")}
            >
              内置参照项目源码 (Notes 示例)
            </button>
            <button
              type="button"
              className={`ch-preset-btn ${importKind === "git" ? "active" : ""}`}
              onClick={() => setImportKind("git")}
            >
              自定义 Git 仓库 URL
            </button>
          </div>

          {importKind === "reference" ? (
            <span className="ch-field-hint">
              将导入内置参照全栈脚手架（`p0-reference-input-set-r1`）至项目托管仓库；Worker 登记完成后会自动出现在上方下拉框。
            </span>
          ) : (
            <div className="ch-form-row">
              <label className="ch-field">
                <span className="ch-field-label">Git 仓库地址 (`repository_url`)</span>
                <input
                  className="ch-input ch-input-mono"
                  value={repoUrl}
                  onChange={e => setRepoUrl(e.target.value)}
                  placeholder="https://github.com/org/repo.git"
                />
              </label>
              <label className="ch-field">
                <span className="ch-field-label">分支 / 引用 (`git_ref`)</span>
                <input
                  className="ch-input ch-input-mono"
                  value={gitRef}
                  onChange={e => setGitRef(e.target.value)}
                  placeholder="main"
                />
              </label>
            </div>
          )}

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => setImportOpen(false)} disabled={importing}>
              收起
            </button>
            <ActionButton
              type="button"
              size="sm"
              variant="primary"
              disabled={importing || !!importDisabledReason || (importKind === "git" && !repoUrl.trim())}
              disabledReason={importDisabledReason ?? (importKind === "git" && !repoUrl.trim() ? "请填写 Git 仓库地址" : undefined)}
              onClick={() => void handleImport()}
            >
              {importing ? "正在受理导入…" : importKind === "reference" ? "一键导入参照源码" : "导入该 Git 仓库"}
            </ActionButton>
          </div>
        </div>
      )}
      {importError && <ErrorNotice code={importError} prefix="提交源码导入失败" />}
    </div>
  );
}
