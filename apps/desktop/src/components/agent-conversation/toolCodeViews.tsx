import { Highlight, type PrismTheme } from "prism-react-renderer";
import { useEffect, useMemo, useRef, useState } from "react";
import { parseUnifiedDiff, type DiffLine } from "../../lib/format";
import type { AgentToolIoView } from "../../types";
import { IconArrowUpRight, IconCheck, IconCopy } from "../Icons";
import { formatDurationMs, isSafeHttpUrl, openSafeExternalUrl } from "./sessionFormatters";
import type { ToolCallFeedItem } from "./sessionStreamReducer";

export const cloudhelmPrismTheme: PrismTheme = {
  plain: {
    color: "var(--syntax-plain, var(--fg-pre))",
    backgroundColor: "var(--bg-pre)",
  },
  styles: [
    { types: ["comment", "prolog", "doctype", "cdata"], style: { color: "var(--syntax-comment, var(--text-muted))", fontStyle: "italic" } },
    { types: ["keyword", "operator", "boolean"], style: { color: "var(--syntax-keyword, var(--accent-text))" } },
    { types: ["string", "char", "regex", "url"], style: { color: "var(--syntax-string, var(--danger-fg))" } },
    { types: ["number", "constant", "symbol"], style: { color: "var(--syntax-number, var(--info-fg))" } },
    { types: ["function", "class-name"], style: { color: "var(--syntax-function, var(--subagent-fg, var(--accent-text)))" } },
    { types: ["builtin", "namespace", "type-definition"], style: { color: "var(--syntax-type, var(--success-fg))" } },
    { types: ["attr-name", "property", "tag"], style: { color: "var(--syntax-attr, var(--warn-fg))" } },
    { types: ["punctuation"], style: { color: "var(--syntax-punctuation, var(--text-secondary))" } },
    { types: ["deleted"], style: { color: "var(--syntax-deleted, var(--danger-fg))" } },
    { types: ["inserted"], style: { color: "var(--syntax-inserted, var(--success-fg))" } },
  ],
};

const EXT_TO_LANG: Record<string, string> = {
  ts: "tsx", tsx: "tsx", mts: "typescript", cts: "typescript",
  js: "jsx", jsx: "jsx", mjs: "javascript", cjs: "javascript",
  py: "python", rs: "rust", go: "go", json: "json", css: "css",
  scss: "scss", html: "markup", xml: "markup", svg: "markup",
  md: "markdown", yml: "yaml", yaml: "yaml", toml: "toml",
  sh: "bash", bash: "bash", zsh: "bash", sql: "sql",
  diff: "diff", patch: "diff", dockerfile: "docker",
};

export function inferPrismLanguage(path?: string | null, fallback = "text"): string {
  if (!path) return fallback;
  const base = path.split(/[\\/]/).pop()?.toLowerCase() ?? "";
  if (base === "dockerfile" || base.startsWith("dockerfile.")) return "docker";
  const ext = base.includes(".") ? base.split(".").pop() ?? "" : "";
  return EXT_TO_LANG[ext] ?? fallback;
}

export function asRecord(val: unknown): Record<string, unknown> | null {
  return val && typeof val === "object" && !Array.isArray(val) ? (val as Record<string, unknown>) : null;
}

export function asStr(val: unknown): string | null {
  return typeof val === "string" && val.length > 0 ? val : null;
}

export function asNum(val: unknown): number | null {
  return typeof val === "number" && Number.isFinite(val) ? val : null;
}

export function useCopyText() {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(timerRef.current), []);
  const copy = (text: string) => {
    void navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 1500);
    }).catch(() => {});
  };
  return { copied, copy };
}

function extractPathFromSummary(summary?: string | null): string | null {
  if (!summary) return null;
  const m = /(?:^|\s)path=([^\s]+)/.exec(summary);
  return m ? m[1] : null;
}

function buildEditDiffLines(
  args: Record<string, unknown> | null,
  out: Record<string, unknown> | null,
  summary?: string | null,
): { lines: DiffLine[]; additions: number; deletions: number; newCode: string } {
  const unified = asStr(out?.diff) ?? asStr(out?.patch) ?? asStr(args?.patch);
  if (unified) {
    const parsed = parseUnifiedDiff(unified);
    const addedCode = parsed.lines.filter(l => l.kind === "add" || l.kind === "ctx").map(l => l.text.slice(1)).join("\n");
    return {
      lines: parsed.lines,
      additions: asNum(out?.lines_added) ?? parsed.additions,
      deletions: asNum(out?.lines_removed) ?? parsed.deletions,
      newCode: addedCode,
    };
  }

  const lines: DiffLine[] = [];
  let additions = 0;
  let deletions = 0;
  const newPieces: string[] = [];
  const contentUtf8 = asStr(args?.content_utf8);

  if (contentUtf8) {
    contentUtf8.replace(/\r\n/g, "\n").split("\n").forEach((line, idx) => {
      additions += 1;
      lines.push({ kind: "add", oldLine: null, newLine: idx + 1, text: `+${line}` });
    });
    newPieces.push(contentUtf8);
  } else {
    const editsRaw = Array.isArray(args?.edits)
      ? args.edits
      : (args?.old_text !== undefined || args?.new_text !== undefined)
        ? [{ old_text: args?.old_text, new_text: args?.new_text }]
        : [];
    editsRaw.forEach((raw, idx) => {
      const hunk = asRecord(raw);
      if (!hunk) return;
      if (editsRaw.length > 1) {
        lines.push({ kind: "hunk", oldLine: null, newLine: null, text: `@@ 修改片段 ${idx + 1} @@` });
      }
      const oldText = typeof hunk.old_text === "string" ? hunk.old_text : "";
      const newText = typeof hunk.new_text === "string" ? hunk.new_text : "";
      let oldLn = 1;
      let newLn = 1;
      if (oldText) {
        for (const l of oldText.replace(/\r\n/g, "\n").split("\n")) {
          deletions += 1;
          lines.push({ kind: "del", oldLine: oldLn++, newLine: null, text: `-${l}` });
        }
      }
      if (newText) {
        newPieces.push(newText);
        for (const l of newText.replace(/\r\n/g, "\n").split("\n")) {
          additions += 1;
          lines.push({ kind: "add", oldLine: null, newLine: newLn++, text: `+${l}` });
        }
      }
    });
  }

  if (lines.length === 0 && summary) {
    let oldLn = 1;
    let newLn = 1;
    for (const rawLine of summary.split("\n")) {
      if (rawLine.startsWith("path=") && lines.length === 0) continue;
      if (rawLine.startsWith("@@")) {
        lines.push({ kind: "hunk", oldLine: null, newLine: null, text: rawLine });
      } else if (rawLine.startsWith("- ")) {
        deletions += 1;
        lines.push({ kind: "del", oldLine: oldLn++, newLine: null, text: `-${rawLine.slice(2)}` });
      } else if (rawLine.startsWith("+ ")) {
        additions += 1;
        lines.push({ kind: "add", oldLine: null, newLine: newLn++, text: `+${rawLine.slice(2)}` });
        newPieces.push(rawLine.slice(2));
      } else if (rawLine.length > 0) {
        lines.push({ kind: "ctx", oldLine: oldLn++, newLine: newLn++, text: ` ${rawLine}` });
      }
    }
  }

  return {
    lines,
    additions: asNum(out?.lines_added) ?? additions,
    deletions: asNum(out?.lines_removed) ?? deletions,
    newCode: newPieces.join("\n"),
  };
}

export function DiffToolView({ item, io }: { item: ToolCallFeedItem; io?: AgentToolIoView | null }) {
  const args = asRecord(io?.arguments);
  const out = asRecord(io?.output);
  const { copied, copy } = useCopyText();
  const filePath = asStr(args?.path) ?? asStr(out?.path) ?? extractPathFromSummary(item.argumentsSummary) ?? "未命名文件";
  const actionKey = item.action || item.toolName;
  const opLabel = actionKey.includes("create") ? "新建" : actionKey.includes("delete") ? "删除" : "修改";
  const diff = useMemo(
    () => buildEditDiffLines(args, out, item.argumentsSummary ?? item.outputSummary),
    [args, out, item.argumentsSummary, item.outputSummary],
  );

  return (
    <div className="ch-tool-diff-box">
      <div className="ch-tool-subhead">
        <div className="ch-tool-subhead-left">
          <span className="ch-msg-badge">{opLabel}</span>
          <span className="ch-tool-path" title={filePath}>{filePath}</span>
        </div>
        <div className="ch-row" style={{ gap: 8 }}>
          <span className="ch-tool-diff-stats">
            <span className="ch-tool-diff-add">+{diff.additions}</span>
            <span className="ch-tool-diff-del">-{diff.deletions}</span>
          </span>
          {diff.newCode && (
            <button type="button" className={`ch-copy-icon-btn${copied ? " copied" : ""}`} onClick={() => copy(diff.newCode)}>
              {copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
              <span>{copied ? "已复制" : "复制新代码"}</span>
            </button>
          )}
        </div>
      </div>
      {diff.lines.length > 0 ? (
        <div className="ch-tool-diff-lines">
          {diff.lines.map((line, idx) => {
            const sign = line.kind === "add" ? "+" : line.kind === "del" ? "-" : line.kind === "hunk" ? "" : " ";
            const body = (line.kind === "add" || line.kind === "del" || line.kind === "ctx") ? line.text.slice(1) : line.text;
            const ln = line.kind === "del" ? line.oldLine : line.newLine ?? line.oldLine;
            return (
              <div key={idx} className={`ch-tool-diff-row ${line.kind}`}>
                <span className="ch-tool-diff-gutter">{ln ?? ""}</span>
                <span className="ch-tool-diff-sign">{sign}</span>
                <span className="ch-tool-diff-text">{body}</span>
              </div>
            );
          })}
        </div>
      ) : (
        <div className="ch-muted" style={{ padding: "8px 10px" }}>
          {item.outputSummary || (opLabel === "删除" ? "文件已删除" : "暂无差异正文")}
        </div>
      )}
    </div>
  );
}

export function TerminalToolView({ item, io }: { item: ToolCallFeedItem; io?: AgentToolIoView | null }) {
  const args = asRecord(io?.arguments);
  const out = asRecord(io?.output);
  const [wrap, setWrap] = useState(false);
  const { copied, copy } = useCopyText();

  const argv = Array.isArray(args?.argv) ? args.argv.map(String).join(" ") : null;
  const cmdLabel = argv
    ?? (asStr(args?.suite_id) ? `测试套件: ${args?.suite_id}` : null)
    ?? (asStr(args?.target_id) ? `静态检查: ${args?.target_id}` : null)
    ?? (asStr(args?.phase) ? `验收阶段: ${args?.phase}` : null)
    ?? (asStr(args?.service) ? `服务日志: ${args?.service}` : null)
    ?? item.argumentsSummary
    ?? item.toolName;

  const workingDir = asStr(args?.working_dir);
  const exitCode = asNum(out?.exit_code);
  const duration = io?.duration_ms ?? item.durationMs;

  let stdout = asStr(out?.stdout) ?? "";
  const stderr = asStr(out?.stderr) ?? "";
  if (!stdout && Array.isArray(out?.lines)) {
    stdout = out.lines.map(entry => {
      if (typeof entry === "string") return entry;
      const rec = asRecord(entry);
      return asStr(rec?.line) ?? asStr(rec?.text) ?? asStr(rec?.message) ?? JSON.stringify(entry);
    }).join("\n");
  }
  if (!stdout && !stderr && item.outputSummary) stdout = item.outputSummary;
  const copyPayload = [`$ ${cmdLabel}`, stdout, stderr].filter(Boolean).join("\n");

  return (
    <div className="ch-tool-term">
      <div className="ch-tool-term-head">
        <span className="ch-tool-term-cmd" title={cmdLabel}>
          $ {cmdLabel}{workingDir && workingDir !== "." ? `  (${workingDir})` : ""}
        </span>
        <div className="ch-tool-term-meta">
          {exitCode !== null && (
            <span className={`ch-tool-term-exit ${exitCode === 0 ? "ok" : "err"}`}>exit {exitCode}</span>
          )}
          {duration !== null && <span>{formatDurationMs(duration)}</span>}
          <button type="button" className="ch-tool-term-btn" onClick={() => setWrap(w => !w)}>
            {wrap ? "取消换行" : "自动换行"}
          </button>
          <button type="button" className="ch-tool-term-btn" onClick={() => copy(copyPayload)}>
            {copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
            <span>{copied ? "已复制" : "复制"}</span>
          </button>
        </div>
      </div>
      <div className={`ch-tool-term-body${wrap ? " wrap" : ""}`}>
        {stdout && <pre className="ch-tool-term-pre">{stdout}</pre>}
        {stderr && <pre className="ch-tool-term-pre ch-tool-term-stderr">{stderr}</pre>}
        {!stdout && !stderr && <span style={{ color: "var(--term-muted)" }}>无标准输出</span>}
      </div>
    </div>
  );
}

export function CodeToolView({ item, io }: { item: ToolCallFeedItem; io?: AgentToolIoView | null }) {
  const args = asRecord(io?.arguments);
  const out = asRecord(io?.output);
  const { copied, copy } = useCopyText();
  const [expandedAll, setExpandedAll] = useState(false);

  const filePath = asStr(args?.path) ?? asStr(out?.path) ?? extractPathFromSummary(item.argumentsSummary);
  const url = asStr(out?.final_url) ?? asStr(args?.url) ?? asStr(out?.url);
  const targetLabel = filePath ?? url ?? item.toolName;
  const startLine = asNum(out?.start_line) ?? asNum(args?.start_line) ?? 1;
  const endLine = asNum(out?.end_line);
  const totalLines = asNum(out?.total_lines);
  const rangeLabel = endLine !== null
    ? `L${startLine}–L${endLine}${totalLines ? ` / ${totalLines}` : ""}`
    : startLine > 1 ? `L${startLine}+` : null;

  const rawCode = asStr(out?.content)
    ?? asStr(out?.diff)
    ?? asStr(out?.text)
    ?? (out?.files ? JSON.stringify(out.files, null, 2) : null)
    ?? item.outputSummary
    ?? "";

  const isDiffTool = (item.action || item.toolName).includes("diff");
  const language = isDiffTool ? "diff" : inferPrismLanguage(filePath, out?.files ? "json" : "text");
  const allLines = useMemo(() => rawCode.replace(/\r\n/g, "\n").split("\n"), [rawCode]);
  const isLong = allLines.length > 28;
  const displayedCode = isLong && !expandedAll ? allLines.slice(0, 28).join("\n") : rawCode;
  const safeUrl = url ? isSafeHttpUrl(url) : null;

  return (
    <div className="ch-tool-code-box">
      <div className="ch-tool-subhead">
        <div className="ch-tool-subhead-left">
          {safeUrl ? (
            <a className="ch-tool-web-title" href={safeUrl} onClick={e => { e.preventDefault(); openSafeExternalUrl(safeUrl); }}>
              <span>{safeUrl}</span>
              <IconArrowUpRight size={14} />
            </a>
          ) : (
            <span className="ch-tool-path" title={targetLabel}>{targetLabel}</span>
          )}
          {rangeLabel && <span className="ch-code-tag">{rangeLabel}</span>}
        </div>
        <div className="ch-row" style={{ gap: 6 }}>
          {isLong && (
            <button type="button" className="ch-btn ch-btn-xs ch-btn-ghost" onClick={() => setExpandedAll(v => !v)}>
              {expandedAll ? "收起" : `展开全部 (${allLines.length} 行)`}
            </button>
          )}
          {rawCode && (
            <button type="button" className={`ch-copy-icon-btn${copied ? " copied" : ""}`} onClick={() => copy(rawCode)}>
              {copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
              <span>{copied ? "已复制" : "复制"}</span>
            </button>
          )}
        </div>
      </div>
      <div className="ch-tool-code-scroll">
        <Highlight theme={cloudhelmPrismTheme} code={displayedCode} language={language}>
          {({ tokens, getLineProps, getTokenProps }) => (
            <pre className="ch-tool-code-pre">
              {tokens.map((line, i) => (
                <div key={i} {...getLineProps({ line, className: "ch-tool-code-line" })}>
                  <span className="ch-tool-code-ln">{startLine + i}</span>
                  <span>
                    {line.map((token, key) => <span key={key} {...getTokenProps({ token })} />)}
                  </span>
                </div>
              ))}
            </pre>
          )}
        </Highlight>
      </div>
    </div>
  );
}
