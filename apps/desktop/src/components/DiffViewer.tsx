import { useEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { parseUnifiedDiff, type DiffLine } from "../lib/format";
import { preferredScrollBehavior } from "../lib/windowTheme";
import type { AgentDiff } from "../types";
import { IconAlert, IconCheck, IconChevronDown, IconChevronRight, IconClose, IconCode, IconCopy } from "./Icons";
import { Callout, IdChip } from "./Primitives";

function extractCleanDiffCode(lines: DiffLine[]): string {
  return lines
    .filter(line => line.kind === "add" || line.kind === "ctx")
    .map(line => {
      if (line.kind === "add") return line.text.slice(1);
      return line.text.startsWith(" ") ? line.text.slice(1) : line.text;
    })
    .join("\n");
}

export function DiffViewer({
  diff,
  onClose,
  title = "工作区差异",
  focusPath,
}: {
  diff: AgentDiff;
  title?: string;
  focusPath?: string;
  onClose?: () => void;
}) {
  const parsedFiles = useMemo(
    () => diff.files.map(file => ({
      file,
      parsed: file.patch !== null ? parseUnifiedDiff(file.patch) : null,
    })),
    [diff.files],
  );

  const fileRefs = useRef(new Map<string, HTMLDivElement>());
  const copyTimers = useRef(new Map<string, number>());

  const [wrapLines, setWrapLines] = useState(false);
  const [activePath, setActivePath] = useState<string | null>(focusPath ?? null);
  const [copyStates, setCopyStates] = useState<Record<string, "copied" | "failed">>({});

  const [openMap, setOpenMap] = useState<Record<string, boolean>>(() => {
    const initial: Record<string, boolean> = {};
    diff.files.forEach((f, idx) => {
      initial[f.path] = focusPath ? f.path === focusPath : idx < 4;
    });
    return initial;
  });

  useEffect(() => {
    const next: Record<string, boolean> = {};
    diff.files.forEach((f, idx) => {
      next[f.path] = focusPath ? f.path === focusPath : idx < 4;
    });
    setOpenMap(next);
    setActivePath(focusPath ?? null);
  }, [diff, focusPath]);

  useEffect(() => {
    if (!focusPath) return;
    setOpenMap(prev => ({ ...prev, [focusPath]: true }));
    const frame = window.requestAnimationFrame(() => {
      const node = fileRefs.current.get(focusPath);
      node?.scrollIntoView({ behavior: preferredScrollBehavior(), block: "start" });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [focusPath, diff]);

  useEffect(() => {
    return () => {
      for (const id of copyTimers.current.values()) {
        window.clearTimeout(id);
      }
      copyTimers.current.clear();
    };
  }, []);

  const totals = useMemo(() => parsedFiles.reduce(
    (acc, item) => ({
      add: acc.add + (item.parsed?.additions ?? 0),
      del: acc.del + (item.parsed?.deletions ?? 0),
    }),
    { add: 0, del: 0 },
  ), [parsedFiles]);

  const setAll = (expanded: boolean) => {
    const next: Record<string, boolean> = {};
    diff.files.forEach(f => { next[f.path] = expanded; });
    setOpenMap(next);
  };

  const jumpToFile = (path: string) => {
    setActivePath(path);
    setOpenMap(prev => ({ ...prev, [path]: true }));
    window.requestAnimationFrame(() => {
      fileRefs.current.get(path)?.scrollIntoView({ behavior: preferredScrollBehavior(), block: "start" });
    });
  };

  const setFileCopyState = (path: string, state: "copied" | "failed") => {
    const existing = copyTimers.current.get(path);
    if (existing !== undefined) window.clearTimeout(existing);
    setCopyStates(prev => ({ ...prev, [path]: state }));
    const timer = window.setTimeout(() => {
      copyTimers.current.delete(path);
      setCopyStates(prev => {
        const next = { ...prev };
        delete next[path];
        return next;
      });
    }, state === "failed" ? 2000 : 1400);
    copyTimers.current.set(path, timer);
  };

  const copyFileCode = (e: MouseEvent<HTMLButtonElement>, path: string, lines: DiffLine[]) => {
    e.stopPropagation();
    const text = extractCleanDiffCode(lines);
    if (!navigator.clipboard?.writeText) {
      setFileCopyState(path, "failed");
      return;
    }
    void navigator.clipboard.writeText(text)
      .then(() => setFileCopyState(path, "copied"))
      .catch(() => setFileCopyState(path, "failed"));
  };

  return (
    <section className="ch-section">
      <div className="ch-section-head">
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <h3 className="ch-section-title">
            <IconCode size={15} />
            <span>{title} ({diff.files.length} 个文件)</span>
          </h3>
          <span className="ch-diff-stats">
            <span className="ch-diff-stat-add">+{totals.add}</span>
            <span className="ch-diff-stat-del">-{totals.del}</span>
          </span>
          {diff.workspace_id && <IdChip value={diff.workspace_id} label="工作区" />}
          <IdChip value={diff.work_item_id} label="工作项" />
        </div>
        <div className="ch-btn-group">
          {diff.files.length > 0 && (
            <>
              <button
                type="button"
                className={`ch-btn ch-btn-sm ${wrapLines ? "ch-btn-primary" : ""}`.trim()}
                aria-pressed={wrapLines}
                onClick={() => setWrapLines(v => !v)}
              >
                自动换行
              </button>
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => setAll(true)}>全部展开</button>
              <button type="button" className="ch-btn ch-btn-sm" onClick={() => setAll(false)}>全部折叠</button>
            </>
          )}
          {onClose && (
            <button type="button" className="ch-btn ch-btn-ghost ch-btn-icon" onClick={onClose} aria-label="收起差异视图">
              <IconClose size={14} />
            </button>
          )}
        </div>
      </div>

      {diff.truncated && (
        <Callout tone="warn">差异列表已截断，仅展示服务端返回范围内的文件补丁。</Callout>
      )}

      {diff.files.length >= 2 && (
        <div className="ch-diff-toc" role="navigation" aria-label="变更文件目录">
          {parsedFiles.map(({ file, parsed }) => {
            const isCurrent = activePath === file.path;
            return (
              <button
                key={file.path}
                type="button"
                className={`ch-diff-toc-btn ${isCurrent ? "active" : ""}`.trim()}
                title={file.path}
                onClick={() => jumpToFile(file.path)}
              >
                <span>{file.path}</span>
                {parsed && (
                  <span className="ch-diff-stats">
                    <span className="ch-diff-stat-add">+{parsed.additions}</span>
                    <span className="ch-diff-stat-del">-{parsed.deletions}</span>
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}

      {diff.files.length === 0 ? (
        <p className="ch-muted">本次查询没有返回文件差异。</p>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {parsedFiles.map(({ file, parsed }) => {
            const isOpen = openMap[file.path] ?? false;
            const isFocused = Boolean(activePath && file.path === activePath);
            const copyState = copyStates[file.path];
            const hasCopyableCode = Boolean(parsed && parsed.lines.some(l => l.kind === "add" || l.kind === "ctx"));
            return (
              <div
                className="ch-diff-file"
                key={file.path}
                ref={el => {
                  if (el) fileRefs.current.set(file.path, el);
                  else fileRefs.current.delete(file.path);
                }}
                style={isFocused ? { borderColor: "var(--accent)" } : undefined}
              >
                <div
                  className="ch-diff-head"
                  role="button"
                  tabIndex={0}
                  onClick={() => setOpenMap(prev => ({ ...prev, [file.path]: !isOpen }))}
                  onKeyDown={e => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setOpenMap(prev => ({ ...prev, [file.path]: !isOpen }));
                    }
                  }}
                >
                  <span className="ch-diff-path">
                    {isOpen ? <IconChevronDown size={13} /> : <IconChevronRight size={13} />}
                    <span>{file.path}</span>
                    {file.binary && <span className="ch-code-tag">二进制</span>}
                    {file.truncated && <span className="ch-code-tag">已截断</span>}
                    {file.reason_code && <span className="ch-code-tag">{file.reason_code}</span>}
                  </span>
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                    {parsed && hasCopyableCode && (
                      <button
                        type="button"
                        className="ch-btn ch-btn-sm ch-btn-ghost"
                        onClick={e => copyFileCode(e, file.path, parsed.lines)}
                        onKeyDown={e => e.stopPropagation()}
                      >
                        {copyState === "copied" ? (
                          <IconCheck size={12} />
                        ) : copyState === "failed" ? (
                          <IconAlert size={12} />
                        ) : (
                          <IconCopy size={12} />
                        )}
                        <span>
                          {copyState === "copied"
                            ? "已复制"
                            : copyState === "failed"
                              ? "复制失败"
                              : "复制代码"}
                        </span>
                      </button>
                    )}
                    {parsed && (
                      <span className="ch-diff-stats">
                        <span className="ch-diff-stat-add">+{parsed.additions}</span>
                        <span className="ch-diff-stat-del">-{parsed.deletions}</span>
                      </span>
                    )}
                  </span>
                </div>

                {isOpen && (
                  <div className={`ch-diff-body ${wrapLines ? "wrap" : ""}`.trim()}>
                    {file.reason_code && file.patch === null && (
                      <div style={{ padding: "8px 12px" }} className="ch-muted">
                        未返回补丁正文，原因码：<span className="ch-code-inline">{file.reason_code}</span>
                      </div>
                    )}
                    {parsed && parsed.lines.length === 0 && (
                      <div style={{ padding: "8px 12px" }} className="ch-muted">空补丁。</div>
                    )}
                    {parsed && parsed.lines.map((line, i) => (
                      <div className={`ch-diff-line ${line.kind}`} key={i}>
                        <span className="ch-diff-ln">{line.oldLine ?? ""}</span>
                        <span className="ch-diff-ln">{line.newLine ?? ""}</span>
                        <span className="ch-diff-code">{line.text}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
