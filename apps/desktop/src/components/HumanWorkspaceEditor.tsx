import { useEffect, useState } from "react";
import { codeOf, sessionChanged, taskPath } from "../api";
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
  paths?: string[];
  writeDisabled?: string;
  returnDisabled?: string;
  onRefresh: () => void;
  onReturn: () => void;
};

export function HumanWorkspaceEditor({
  hub, route, editor, version, workspace, paths, writeDisabled, returnDisabled, onRefresh, onReturn,
}: EditorProps) {
  const [path, setPath] = useState(paths?.[0] ?? "");
  const [relativePath, setRelativePath] = useState("");
  const [opened, setOpened] = useState<WorkspaceEditorView | null>(null);
  const [draft, setDraft] = useState<string | null>(null);
  const [reload, setReload] = useState(0);
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [operationId, setOperationId] = useState<string | null>(null);
  const [message, setMessage] = useState("");
  const [review, setReview] = useState<{ digest: string; diff: AgentDiff } | null>(null);
  const [reviewing, setReviewing] = useState(false);
  const [reviewError, setReviewError] = useState("");
  const source = opened?.content_utf8 ?? "";
  const bom = source.startsWith("\uFEFF") ? "\uFEFF" : "";
  const original = source.slice(bom.length).replace(/\r\n/g, "\n");
  const text = draft ?? original;
  const dirty = text !== original;
  const content = bom + (source.includes("\r\n") ? text.replace(/\n/g, "\r\n") : text);
  const encoded = new TextEncoder().encode(content);
  const pending = submitting || !!operationId;
  const pathLocked = dirty || pending || !editor;
  const stale = !!editor && !!opened && (opened.manifest_digest !== editor.manifest_digest
    || opened.binding.write_generation !== editor.binding.write_generation);
  const saveDisabled = writeDisabled ?? (pending ? "请等待写入结果" : stale ? "工作区已变化，请重新读取文件"
    : !dirty ? "没有要保存的改动" : encoded.byteLength > 48 * 1024 ? "文件超过 48 KiB" : undefined);
  const reviewDisabled = returnDisabled ?? (pending ? "请先核对写入结果" : dirty ? "请先保存或放弃草稿" : undefined);

  useEffect(() => {
    if (!path || !editor || dirty || operationId) return;
    let current = true;
    setOpened(null);
    setDraft(null);
    setError("");
    void hub.postRead<WorkspaceEditorView>(route + "/editor", { path }).then(
      value => { if (current) setOpened(value); },
      reason => { if (current && !sessionChanged(reason)) setError(codeOf(reason)); },
    );
    return () => { current = false; };
  }, [path, editor?.manifest_digest, editor?.binding.write_generation, operationId, reload]);

  useEffect(() => {
    if (!operationId || workspace.pending_operation_ids.includes(operationId)) return;
    let current = true;
    void hub.query<WriteOperation>(route + "/operations/" + encodeURIComponent(operationId), () => current).then(
      value => {
        if (!current || value.state !== "registered" || !value.registration) return;
        setOperationId(null);
        if (value.registration.receipt.outcome === "applied") {
          setDraft(null);
          setOpened(null);
          setMessage(value.registration.applicable ? "执行器已确认写入 " + path : "文件已写入，但任务输入发生变化，请重新核对。");
        } else setError("执行器未写入文件，草稿已保留。请先核对工作区。");
      },
      reason => { if (current && !sessionChanged(reason)) setError(codeOf(reason)); },
    );
    return () => { current = false; };
  }, [operationId, workspace]);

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
      if (outcome.ok) setOperationId(outcome.receipt?.result.operation_id as string);
      else if (outcome.error) setError(outcome.error);
      onRefresh();
    } catch (reason) {
      setError(codeOf(reason));
    } finally {
      setSubmitting(false);
    }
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

  return (
    <div className="ch-form-stack">
      <Callout>你已接手这个工作区。请先保存改动，再核对并交还。离开页面会丢失未保存的草稿，已接手的工作区不会自动交还。</Callout>
      {paths ? (
        <label className="ch-field">
          <span className="ch-field-label">本项可修改的文件</span>
          <select className="ch-select ch-input-mono" value={path} disabled={pathLocked}
            onChange={event => { setPath(event.target.value); setMessage(""); }}>
            {paths.map(value => <option key={value} value={value}>{value}</option>)}
          </select>
        </label>
      ) : (
        <div className="ch-btn-group">
          <input className="ch-input ch-input-mono" aria-label="文件相对路径" placeholder="输入文件相对路径"
            value={relativePath} disabled={pathLocked} onChange={event => setRelativePath(event.target.value)} />
          <ActionButton size="sm" disabled={!relativePath.trim() || pathLocked}
            onClick={() => { setPath(relativePath.trim()); setMessage(""); setReload(count => count + 1); }}>
            打开或新建
          </ActionButton>
        </div>
      )}
      {opened && (
        <>
          <label className="ch-field">
            <span className="ch-field-label">{opened.file ? "编辑" : "新建"} {path} · UTF-8 · {encoded.byteLength} 字节 / 48 KiB</span>
            <textarea className="ch-textarea ch-input-mono" rows={12} spellCheck={false}
              value={text} readOnly={pending || !!writeDisabled || stale}
              onChange={event => { setDraft(event.target.value); setMessage(""); setReview(null); }} />
          </label>
          <div className="ch-btn-group">
            <ActionButton size="sm" variant="primary" disabled={!!saveDisabled} disabledReason={saveDisabled}
              onClick={() => void save()}>{pending ? "等待写入结果…" : "保存到工作区"}</ActionButton>
            {(dirty || stale) && (
              <ActionButton size="sm" disabled={pending} onClick={() => {
                setDraft(null); setReload(count => count + 1);
              }}>放弃草稿并重新读取</ActionButton>
            )}
            {(dirty || stale) && <span className="ch-muted">{saveDisabled ?? "有尚未保存的改动"}</span>}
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
        <>
          <span className="ch-muted">以下差异与工作区起始提交对比，也包括接手前的改动。交还后可以单独查看本次接手的差异。</span>
          <DiffViewer diff={review.diff} onClose={() => setReview(null)} />
        </>
      )}
      <div className="ch-btn-group">
        <ActionButton size="sm" disabled={reviewing || !!reviewDisabled} disabledReason={reviewDisabled}
          onClick={onReturn}>交还工作区</ActionButton>
        <span className="ch-muted">交还会停止人工编辑。核对并确认输入后，原会话才能继续开发。</span>
      </div>
    </div>
  );
}
