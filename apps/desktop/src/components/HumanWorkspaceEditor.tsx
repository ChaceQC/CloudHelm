import { useEffect, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
import { clearDraft, makeDraftKey, readDraft, writeDraft } from "../lib/drafts";
import { formatBytes } from "../lib/format";
import type { AgentDiff, EngineeringRef, WorkspaceBindingView, WorkspaceView } from "../types";
import type { Hub } from "../useHub";
import { DiffViewer } from "./DiffViewer";
import { ActionButton, Callout, ErrorNotice, IdChip } from "./Primitives";

export type WorkspaceEditorView = {
  input_set_ref: EngineeringRef;
  binding: WorkspaceBindingView;
  manifest_digest: string;
  file: { path: string; mode: "100644" | "100755"; size_bytes: number; content_digest: string } | null;
  content_utf8: string | null;
};

type WriteOperation = {
  state: "accepted" | "registered";
  registration: { applicable: boolean; receipt: { outcome: "applied" | "not_applied" } } | null;
};

type EditorProps = {
  hub: Hub;
  route: string;
  editor: WorkspaceEditorView | null;
  version: Record<"expected_version" | "expected_control_revision" | "expected_input_validity_revision", number>;
  workspace: WorkspaceView;
  taskId: string;
  workItemId: string;
  writableGlobs?: string[];
  knownPaths?: string[];
  writeDisabled?: string;
  returnDisabled?: string;
  onRefresh: () => void;
  onReturn: () => void;
};

type WorkspaceFileDraft = {
  text: string;
};

const MAX_EDITOR_BYTES = 1024 * 1024;
const isConcretePath = (value: string) => Boolean(value.trim()) && !/[*?[\]{]/.test(value);

function extractOriginalText(view: WorkspaceEditorView | null): string {
  const source = view?.content_utf8 ?? "";
  const bom = source.startsWith("\uFEFF") ? "\uFEFF" : "";
  return source.slice(bom.length).replace(/\r\n/g, "\n");
}

function readWorkspaceFileDraft(key: string): string | null {
  const saved = readDraft<WorkspaceFileDraft>(key);
  if (!saved || typeof saved !== "object" || typeof saved.text !== "string") return null;
  return saved.text;
}

function clearLastPathIfMatch(lastPathKey: string, targetPath: string): void {
  if (!lastPathKey || !targetPath) return;
  if (readDraft<string>(lastPathKey) === targetPath) {
    clearDraft(lastPathKey);
  }
}

export function HumanWorkspaceEditor({
  hub,
  route,
  editor,
  version,
  workspace,
  taskId,
  workItemId,
  writableGlobs,
  knownPaths,
  writeDisabled,
  returnDisabled,
  onRefresh,
  onReturn,
}: EditorProps) {
  const [diffPaths, setDiffPaths] = useState<string[]>([]);
  const [openedPaths, setOpenedPaths] = useState<string[]>([]);
  const [loadingPaths, setLoadingPaths] = useState(false);

  const candidatePaths = useMemo(() => {
    const merged: string[] = [];
    const seen = new Set<string>();
    const add = (value: string | undefined) => {
      const clean = value?.trim();
      if (!clean || !isConcretePath(clean) || seen.has(clean)) return;
      seen.add(clean);
      merged.push(clean);
    };
    for (const p of diffPaths) add(p);
    for (const p of knownPaths ?? []) add(p);
    for (const p of openedPaths) add(p);
    for (const p of writableGlobs ?? []) add(p);
    return merged;
  }, [diffPaths, knownPaths, openedPaths, writableGlobs]);

  const workspaceId = workspace.workspace.binding.workspace_id;
  const lastPathDraftKey = useMemo(
    () => makeDraftKey("workspace-editor-last-path", taskId, workspaceId),
    [taskId, workspaceId],
  );

  const [path, setPath] = useState(() => {
    const savedPath = readDraft<string>(makeDraftKey("workspace-editor-last-path", taskId, workspaceId));
    if (typeof savedPath === "string" && isConcretePath(savedPath)) return savedPath;
    const first = [...(knownPaths ?? []), ...(writableGlobs ?? [])].find(isConcretePath);
    return first ?? "";
  });
  const [relativePath, setRelativePath] = useState("");
  const [opened, setOpened] = useState<WorkspaceEditorView | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [restoredDraft, setRestoredDraft] = useState(false);
  const [reload, setReload] = useState(0);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [operationId, setOperationId] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [review, setReview] = useState<{ digest: string; diff: AgentDiff } | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [reviewError, setReviewError] = useState("");

  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const gutterRef = useRef<HTMLDivElement | null>(null);
  const pendingSelectionRef = useRef<{ start: number; end: number } | null>(null);
  const savingDraftRef = useRef<{ key: string; path: string } | null>(null);

  const fileDraftKey = useMemo(
    () => (path ? makeDraftKey("workspace-editor", taskId, workspaceId, path) : ""),
    [taskId, workspaceId, path],
  );

  const source = opened?.content_utf8 ?? "";
  const bom = source.startsWith("\uFEFF") ? "\uFEFF" : "";
  const original = extractOriginalText(opened);
  const text = draft ?? original;
  const dirty = text !== original;
  const content = bom + (source.includes("\r\n") ? text.replace(/\n/g, "\r\n") : text);
  const encoded = new TextEncoder().encode(content);
  const pending = submitting || !!operationId;
  const pathLocked = dirty || pending || !editor;
  const stale = !!editor && !!opened && (opened.manifest_digest !== editor.manifest_digest
    || opened.binding.write_generation !== editor.binding.write_generation);
  const readOnly = pending || !!writeDisabled || stale;
  const saveDisabled = writeDisabled ?? (pending ? "请等待写入结果" : stale ? "工作区已变化，请重新读取文件"
    : !dirty ? "没有要保存的改动" : encoded.byteLength > MAX_EDITOR_BYTES ? "文件超过 1 MiB" : undefined);
  const reviewDisabled = returnDisabled ?? (pending ? "请先核对写入结果" : dirty ? "请先保存或放弃草稿" : undefined);
  const lineCount = useMemo(() => text.split("\n").length, [text]);

  const updateDraft = (nextText: string) => {
    setMessage("");
    setReview(null);
    setRestoredDraft(false);
    if (nextText === original) {
      setDraft(null);
      clearDraft(fileDraftKey);
      clearLastPathIfMatch(lastPathDraftKey, path);
    } else {
      setDraft(nextText);
      writeDraft<WorkspaceFileDraft>(fileDraftKey, { text: nextText });
      if (isConcretePath(path)) {
        writeDraft<string>(lastPathDraftKey, path);
      }
    }
  };

  useEffect(() => {
    if (!editor || !taskId || !workItemId) return;
    let active = true;
    setLoadingPaths(true);
    void hub.query<AgentDiff>(
      `${taskPath(taskId)}/agent-diff/${encodeURIComponent(workItemId)}`,
      () => active,
    ).then(
      diff => {
        if (!active) return;
        const nextPaths = (diff.files ?? []).map(file => file.path).filter(isConcretePath);
        setDiffPaths(nextPaths);
      },
      () => {
        // 改动列表读取失败时不阻断手动输入相对路径打开或新建文件
      },
    ).finally(() => {
      if (active) setLoadingPaths(false);
    });
    return () => { active = false; };
  }, [editor?.manifest_digest, taskId, workItemId, reload]);

  useEffect(() => {
    if (!path && candidatePaths.length > 0 && !dirty && !operationId) {
      setPath(candidatePaths[0]);
    }
  }, [path, candidatePaths, dirty, operationId]);

  useEffect(() => {
    if (!path || !editor || dirty || operationId) return;
    let current = true;
    setOpened(null);
    setDraft(null);
    setRestoredDraft(false);
    setError("");
    void hub.postRead<WorkspaceEditorView>(route + "/editor", { path }).then(
      value => {
        if (!current) return;
        setOpened(value);
        if (isConcretePath(path)) {
          setOpenedPaths(prev => (prev.includes(path) ? prev : [...prev, path]));
        }
        const serverOriginal = extractOriginalText(value);
        const saved = readWorkspaceFileDraft(fileDraftKey);
        if (saved !== null) {
          if (saved !== serverOriginal) {
            setDraft(saved);
            setRestoredDraft(true);
          } else {
            clearDraft(fileDraftKey);
            clearLastPathIfMatch(lastPathDraftKey, path);
          }
        }
        if (gutterRef.current) gutterRef.current.scrollTop = 0;
      },
      reason => { if (current && !sessionChanged(reason)) setError(codeOf(reason)); },
    );
    return () => { current = false; };
  }, [path, fileDraftKey, lastPathDraftKey, editor?.manifest_digest, editor?.binding.write_generation, operationId, reload]);

  useEffect(() => {
    if (!operationId || workspace.pending_operation_ids.includes(operationId)) return;
    let current = true;
    void hub.query<WriteOperation>(route + "/operations/" + encodeURIComponent(operationId), () => current).then(
      value => {
        if (!current || value.state !== "registered" || !value.registration) return;
        setOperationId(null);
        const savedTarget = savingDraftRef.current;
        savingDraftRef.current = null;
        if (value.registration.receipt.outcome === "applied") {
          const targetKey = savedTarget?.key || fileDraftKey;
          const targetPath = savedTarget?.path || path;
          clearDraft(targetKey);
          clearLastPathIfMatch(lastPathDraftKey, targetPath);
          setDraft(null);
          setRestoredDraft(false);
          setOpened(null);
          setMessage(value.registration.applicable ? "执行器已确认写入 " + targetPath : "文件已写入，但任务输入发生变化，请重新核对。");
        } else setError("执行器未写入文件，草稿已保留。请先核对工作区。");
      },
      reason => { if (current && !sessionChanged(reason)) setError(codeOf(reason)); },
    );
    return () => { current = false; };
  }, [operationId, workspace, fileDraftKey, lastPathDraftKey, path]);

  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (el && gutterRef.current) {
      gutterRef.current.scrollTop = el.scrollTop;
    }
    const sel = pendingSelectionRef.current;
    if (!sel || !el) return;
    pendingSelectionRef.current = null;
    el.setSelectionRange(sel.start, sel.end);
  }, [text]);

  const save = async () => {
    if (saveDisabled || !opened) return;
    setSubmitting(true);
    setMessage("");
    setError("");
    try {
      const buffer = await crypto.subtle.digest("SHA-256", encoded);
      const hex = Array.from(new Uint8Array(buffer), byte => byte.toString(16).padStart(2, "0")).join("");
      const outcome = await hub.command(route + "/files", {
        request: {
          ...version, kind: "mutate", action: "write", path,
          input_set_ref: opened.input_set_ref,
          expected_workspace_revision: opened.binding.workspace_revision,
          expected_write_generation: opened.binding.write_generation,
          expected_manifest_digest: opened.manifest_digest,
          expected_file: opened.file,
          replacement: { path, mode: opened.file?.mode ?? "100644", size_bytes: encoded.byteLength, content_digest: "sha256:" + hex },
          create_parents: !opened.file,
        },
        content_utf8: content,
      });
      if (outcome.ok) {
        const nextOperationId = typeof outcome.receipt?.result.operation_id === "string"
          ? outcome.receipt.result.operation_id
          : null;
        if (nextOperationId) {
          savingDraftRef.current = { key: fileDraftKey, path };
          setOperationId(nextOperationId);
        }
      } else if (outcome.error) setError(outcome.error);
      onRefresh();
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setSubmitting(false);
    }
  };

  const openManualPath = () => {
    const target = relativePath.trim();
    if (!target || pathLocked) return;
    if (isConcretePath(target)) {
      setOpenedPaths(prev => (prev.includes(target) ? prev : [...prev, target]));
    }
    setPath(target);
    setMessage("");
    setReload(count => count + 1);
  };

  const handleEditorKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key !== "Tab" || readOnly) return;
    event.preventDefault();
    const el = event.currentTarget;
    const start = el.selectionStart;
    const end = el.selectionEnd;

    if (!event.shiftKey) {
      const selected = text.slice(start, end);
      if (selected.includes("\n")) {
        const lineStart = text.lastIndexOf("\n", start - 1) + 1;
        const effectiveEnd = end > start && text[end - 1] === "\n" ? end - 1 : end;
        const blockEndIndex = text.indexOf("\n", effectiveEnd);
        const lineEnd = blockEndIndex === -1 ? text.length : blockEndIndex;
        const lines = text.slice(lineStart, lineEnd).split("\n");
        const indented = lines.map(line => "  " + line).join("\n");
        const nextText = text.slice(0, lineStart) + indented + text.slice(lineEnd);
        pendingSelectionRef.current = { start: start + 2, end: end + lines.length * 2 };
        updateDraft(nextText);
      } else {
        const nextText = text.slice(0, start) + "  " + text.slice(end);
        pendingSelectionRef.current = { start: start + 2, end: start + 2 };
        updateDraft(nextText);
      }
      return;
    }

    const lineStart = text.lastIndexOf("\n", start - 1) + 1;
    const effectiveEnd = end > start && text[end - 1] === "\n" ? end - 1 : end;
    const blockEndIndex = text.indexOf("\n", effectiveEnd);
    const lineEnd = blockEndIndex === -1 ? text.length : blockEndIndex;
    const lines = text.slice(lineStart, lineEnd).split("\n");
    let totalRemoved = 0;
    let firstRemoved = 0;
    const outdented = lines.map((line, index) => {
      let removed = 0;
      if (line.startsWith("  ")) removed = 2;
      else if (line.startsWith(" ") || line.startsWith("\t")) removed = 1;
      if (index === 0) firstRemoved = removed;
      totalRemoved += removed;
      return line.slice(removed);
    }).join("\n");

    if (totalRemoved === 0) return;
    const nextText = text.slice(0, lineStart) + outdented + text.slice(lineEnd);
    const nextStart = Math.max(lineStart, start - firstRemoved);
    const nextEnd = Math.max(nextStart, end - totalRemoved);
    pendingSelectionRef.current = { start: nextStart, end: nextEnd };
    updateDraft(nextText);
  };

  const reviewChanges = async () => {
    if (!editor || reviewDisabled) return;
    setReviewing(true);
    setReviewError("");
    const { task_id, work_item_id } = editor.binding;
    try {
      const diff = await hub.query<AgentDiff>(taskPath(task_id) + "/agent-diff/" + encodeURIComponent(work_item_id));
      setReview({ digest: editor.manifest_digest, diff });
    } catch (reason) {
      if (!sessionChanged(reason)) setReviewError(codeOf(reason));
    } finally {
      setReviewing(false);
    }
  };

  const gutterWidth = Math.max(40, String(lineCount).length * 9 + 18);

  return (
    <div
      className="ch-form-stack"
      onKeyDown={event => {
        if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s" && opened) {
          event.preventDefault();
          if (!saveDisabled) void save();
        }
      }}
    >
      <Callout>你已接手此工作区，修改完成后请保存并交还。</Callout>

      {writableGlobs && writableGlobs.length > 0 && (
        <div className="ch-muted" style={{ fontSize: 12, display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
          <span>允许修改范围：</span>
          {writableGlobs.map(glob => (
            <span key={glob} className="ch-code-inline">{glob}</span>
          ))}
        </div>
      )}

      <label className="ch-field">
        <span className="ch-field-label">
          <span>已改动或最近打开的文件</span>
          {loadingPaths && <span className="ch-muted" style={{ fontSize: 12 }}>正在读取文件列表…</span>}
        </span>
        <select
          className="ch-select ch-input-mono"
          value={candidatePaths.includes(path) ? path : ""}
          disabled={pathLocked || candidatePaths.length === 0}
          onChange={event => {
            const next = event.target.value;
            if (!next) return;
            setPath(next);
            setMessage("");
          }}
        >
          {candidatePaths.length === 0 ? (
            <option value="">{loadingPaths ? "正在加载改动文件…" : "暂无候选文件，可在下方输入相对路径"}</option>
          ) : (
            <>
              {!candidatePaths.includes(path) && <option value="">选择文件…</option>}
              {candidatePaths.map(value => <option key={value} value={value}>{value}</option>)}
            </>
          )}
        </select>
      </label>

      <label className="ch-field">
        <span className="ch-field-label">手动打开或新建文件（相对路径）</span>
        <div style={{ display: "flex", gap: 6 }}>
          <input
            className="ch-input ch-input-mono"
            aria-label="文件相对路径"
            placeholder="输入文件相对路径，按回车打开"
            value={relativePath}
            disabled={pathLocked}
            onChange={event => setRelativePath(event.target.value)}
            onKeyDown={event => {
              if (event.key === "Enter") {
                event.preventDefault();
                openManualPath();
              }
            }}
          />
          <ActionButton size="sm" disabled={!relativePath.trim() || pathLocked} onClick={openManualPath}>
            打开或新建
          </ActionButton>
        </div>
      </label>

      {opened && (
        <>
          <div className="ch-field">
            <div className="ch-field-label">
              <span style={{ display: "inline-flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                <span>{opened.file ? "编辑" : "新建"} <span className="ch-code-inline">{path}</span></span>
                {dirty && (
                  <span className="ch-status warn" role="status">
                    <span className="ch-status-dot" />
                    未保存
                  </span>
                )}
                {restoredDraft && dirty && (
                  <span className="ch-code-tag" role="status">
                    已恢复本地草稿
                  </span>
                )}
              </span>
              <span className="ch-muted" style={{ fontSize: 12 }}>
                UTF-8 · {formatBytes(encoded.byteLength)} / 1 MiB · Ctrl+S 保存
              </span>
            </div>
            <div
              style={{
                display: "flex",
                height: 280,
                minHeight: 180,
                resize: "vertical",
                overflow: "hidden",
                border: "1px solid var(--border-strong)",
                borderRadius: "var(--radius-sm)",
                background: "var(--bg-surface)",
              }}
            >
              <div
                ref={gutterRef}
                aria-hidden="true"
                style={{
                  width: gutterWidth,
                  padding: "8px 8px 24px 6px",
                  background: "var(--bg-subtle)",
                  borderRight: "1px solid var(--border-subtle)",
                  color: "var(--text-faint)",
                  fontFamily: "var(--font-mono)",
                  fontSize: 12,
                  lineHeight: "20px",
                  textAlign: "right",
                  fontVariantNumeric: "tabular-nums",
                  userSelect: "none",
                  overflow: "hidden",
                  flexShrink: 0,
                }}
              >
                {Array.from({ length: lineCount }, (_, idx) => (
                  <div key={idx}>{idx + 1}</div>
                ))}
              </div>
              <textarea
                ref={textareaRef}
                aria-label={`${opened.file ? "编辑" : "新建"} ${path}`}
                spellCheck={false}
                wrap="off"
                value={text}
                readOnly={readOnly}
                onChange={event => updateDraft(event.target.value)}
                onKeyDown={handleEditorKeyDown}
                onScroll={event => {
                  if (gutterRef.current) gutterRef.current.scrollTop = event.currentTarget.scrollTop;
                }}
                style={{
                  flex: 1,
                  minWidth: 0,
                  height: "100%",
                  border: "none",
                  outline: "none",
                  resize: "none",
                  margin: 0,
                  padding: "8px 10px",
                  background: "transparent",
                  color: "var(--text-primary)",
                  fontFamily: "var(--font-mono)",
                  fontSize: 12,
                  lineHeight: "20px",
                  whiteSpace: "pre",
                  overflow: "auto",
                  tabSize: 2,
                }}
              />
            </div>
          </div>
          <div className="ch-btn-group">
            <ActionButton size="sm" variant="primary" disabled={!!saveDisabled} disabledReason={saveDisabled}
              onClick={() => void save()}>{pending ? "等待写入结果…" : "保存到工作区"}</ActionButton>
            {dirty && (
              <ActionButton
                size="sm"
                disabled={pending}
                onClick={() => {
                  clearDraft(fileDraftKey);
                  clearLastPathIfMatch(lastPathDraftKey, path);
                  setDraft(null);
                  setRestoredDraft(false);
                  setMessage("");
                  setReview(null);
                  if (stale) setReload(count => count + 1);
                }}
              >
                {stale ? "放弃草稿并重新读取" : "还原为文件原内容"}
              </ActionButton>
            )}
            {!dirty && stale && (
              <ActionButton size="sm" disabled={pending} onClick={() => setReload(count => count + 1)}>
                重新读取文件
              </ActionButton>
            )}
            {(dirty || stale) && (
              <span className="ch-muted">
                {saveDisabled ?? (restoredDraft ? "已恢复本地草稿，可直接保存或还原为文件原内容" : "有尚未保存的改动")}
              </span>
            )}
          </div>
        </>
      )}
      {operationId && <Callout>写入请求已受理，正在核对执行结果。<IdChip label="操作" value={operationId} /></Callout>}
      {message && <span role="status">{message}</span>}
      {error && <ErrorNotice code={error} prefix="工作区文件" action={
        !pending && !dirty && <ActionButton size="sm" onClick={() => setReload(count => count + 1)}>重新读取</ActionButton>
      } />}

      <div className="ch-btn-group">
        <ActionButton size="sm" disabled={reviewing || !!reviewDisabled} disabledReason={reviewDisabled}
          onClick={() => void reviewChanges()}>{reviewing ? "正在读取差异…" : "核对工作区差异"}</ActionButton>
        {reviewDisabled && <span className="ch-muted">{reviewDisabled}</span>}
      </div>
      {reviewError && <ErrorNotice code={reviewError} prefix="差异查询失败" />}
      {review && review.digest === editor?.manifest_digest && (
        <DiffViewer diff={review.diff} onClose={() => setReview(null)} />
      )}
      <div className="ch-btn-group">
        <ActionButton size="sm" disabled={reviewing || !!reviewDisabled} disabledReason={reviewDisabled}
          onClick={onReturn}>交还工作区</ActionButton>
      </div>
    </div>
  );
}
