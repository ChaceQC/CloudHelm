import { useMemo, useState } from "react";
import { parseUnifiedDiff } from "../lib/format";
import type { AgentDiff } from "../types";
import { IconChevronDown, IconChevronRight, IconClose, IconCode } from "./Icons";
import { Callout, IdChip } from "./Primitives";

export function DiffViewer({ diff, onClose, title = "工作区差异" }: { diff: AgentDiff; title?: string; onClose?: () => void }) {
  const parsedFiles = useMemo(
    () => diff.files.map(file => ({
      file,
      parsed: file.patch !== null ? parseUnifiedDiff(file.patch) : null,
    })),
    [diff.files],
  );

  const [openMap, setOpenMap] = useState<Record<string, boolean>>(() => {
    const initial: Record<string, boolean> = {};
    diff.files.forEach((f, idx) => { initial[f.path] = idx < 4; });
    return initial;
  });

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

      {diff.files.length === 0 ? (
        <p className="ch-muted">本次查询没有返回文件差异。</p>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
          {parsedFiles.map(({ file, parsed }) => {
            const isOpen = openMap[file.path] ?? false;
            return (
              <div className="ch-diff-file" key={file.path}>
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
                  {parsed && (
                    <span className="ch-diff-stats">
                      <span className="ch-diff-stat-add">+{parsed.additions}</span>
                      <span className="ch-diff-stat-del">-{parsed.deletions}</span>
                    </span>
                  )}
                </div>

                {isOpen && (
                  <div className="ch-diff-body">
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
