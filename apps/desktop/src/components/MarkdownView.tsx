import { invoke, isTauri } from "@tauri-apps/api/core";
import { memo, type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { IconCheck, IconCopy } from "./Icons";

const CJK_OR_ZH_PUNCT = /[\u3000-\u303f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uf900-\ufaff\uff00-\uffef\u2014\u2018\u2019\u201c\u201d\u2026]/;

function isSafeHttpUrl(raw: string): string | null {
  if (!raw || raw.length > 4096 || /[\s\u0000-\u001f\u007f]/.test(raw)) return null;
  if (!/^https?:\/\/[^/\\?#]/i.test(raw)) return null;
  try {
    const parsed = new URL(raw);
    if ((parsed.protocol !== "http:" && parsed.protocol !== "https:") || !parsed.hostname) {
      return null;
    }
    return parsed.href;
  } catch {
    return null;
  }
}

function openExternalUrl(url: string): void {
  const safe = isSafeHttpUrl(url);
  if (!safe) return;
  if (isTauri()) {
    void invoke("open_external_url", { url: safe }).catch(() => {});
  } else {
    window.open(safe, "_blank", "noopener,noreferrer");
  }
}

function joinWrappedLines(lines: readonly string[]): string {
  let result = "";
  for (const line of lines) {
    if (!line) continue;
    if (!result) {
      result = line;
      continue;
    }
    const prevChar = result[result.length - 1];
    const nextChar = line[0];
    const noSpace = CJK_OR_ZH_PUNCT.test(prevChar) || CJK_OR_ZH_PUNCT.test(nextChar);
    result += (noSpace ? "" : " ") + line;
  }
  return result;
}

function closeUnclosedFence(source: string): string {
  const lines = source.split("\n");
  let openFenceLen = 0;
  for (const line of lines) {
    const trimmed = line.trim();
    if (openFenceLen === 0) {
      const openMatch = /^(`{3,})([^`]*)$/.exec(trimmed);
      if (openMatch) {
        openFenceLen = openMatch[1].length;
      }
    } else if (new RegExp(`^\`{${openFenceLen},}\\s*$`).test(trimmed)) {
      openFenceLen = 0;
    }
  }
  return openFenceLen > 0 ? `${source}\n${"`".repeat(openFenceLen)}` : source;
}

function renderInline(text: string, allowLinks = true): ReactNode[] {
  const parts: ReactNode[] = [];
  // 每次调用独立创建正则，避免递归解析时共享 lastIndex
  const regex = /(`[^`\n]+`|\[[^\]]+\]\((?:[^()\s]|\([^()\s]*\))+\)|\*\*\*(?!\s)[^*\n]+?(?<!\s)\*\*\*|\*\*(?!\s)(?:[^*\n]|\*(?!\*))+?(?<!\s)\*\*|~~(?!\s)(?:[^~\n]|~(?!~))+?(?<!\s)~~|(?<!\*)\*(?!\*|\s)[^*\n]+?(?<!\s|\*)\*(?!\*))/g;
  let last = 0;
  let match: RegExpExecArray | null;
  let key = 0;

  while ((match = regex.exec(text)) !== null) {
    if (match.index > last) parts.push(text.slice(last, match.index));
    const token = match[0];

    if (token.startsWith("`") && token.endsWith("`")) {
      parts.push(<code className="ch-code-inline" key={key++}>{token.slice(1, -1)}</code>);
    } else if (token.startsWith("[") && token.endsWith(")")) {
      const linkMatch = /^\[([^\]]+)\]\((.+)\)$/.exec(token);
      const safeUrl = allowLinks && linkMatch ? isSafeHttpUrl(linkMatch[2]) : null;
      if (linkMatch && safeUrl) {
        const label = linkMatch[1];
        parts.push(
          <a
            key={key++}
            className="ch-md-link"
            href={safeUrl}
            title={safeUrl}
            onClick={e => {
              e.preventDefault();
              openExternalUrl(safeUrl);
            }}
          >
            {renderInline(label, false)}
          </a>,
        );
      } else {
        parts.push(token);
      }
    } else if (token.startsWith("***") && token.endsWith("***")) {
      parts.push(
        <strong key={key++}>
          <em>{renderInline(token.slice(3, -3), allowLinks)}</em>
        </strong>,
      );
    } else if (token.startsWith("**") && token.endsWith("**")) {
      parts.push(<strong key={key++}>{renderInline(token.slice(2, -2), allowLinks)}</strong>);
    } else if (token.startsWith("~~") && token.endsWith("~~")) {
      parts.push(<del className="ch-md-del" key={key++}>{renderInline(token.slice(2, -2), allowLinks)}</del>);
    } else if (token.startsWith("*") && token.endsWith("*")) {
      parts.push(<em key={key++}>{renderInline(token.slice(1, -1), allowLinks)}</em>);
    } else {
      parts.push(token);
    }

    last = match.index + token.length;
  }

  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

function splitTableRow(line: string): string[] {
  const trimmed = line.trim().replace(/^\|/, "").replace(/\|$/, "");
  return trimmed.split("|").map(cell => cell.trim());
}

function isTableSeparator(line: string): boolean {
  const trimmed = line.trim();
  return /^\|?[\s:-]+(\|[\s:-]+)+\|?$/.test(trimmed);
}

function isHorizontalRule(trimmed: string): boolean {
  return /^([-*_])(\s*\1){2,}$/.test(trimmed);
}

function isBlockBoundary(trimmed: string): boolean {
  return /^(#{1,6}\s+|`{3,}|[-*+]\s+|\d+\.\s+|>(?:\s|$))/.test(trimmed) || isHorizontalRule(trimmed);
}

interface ParsedListLine {
  indent: number;
  ordered: boolean;
  start?: number;
  text: string;
}

interface ListItemNode {
  text: string;
  children: ListGroupNode[];
}

interface ListGroupNode {
  ordered: boolean;
  start?: number;
  indent: number;
  items: ListItemNode[];
}

function parseListLine(rawLine: string): ParsedListLine | null {
  const expanded = rawLine.replace(/^\t+/, tabs => "  ".repeat(tabs.length));
  const unordered = /^( *)([-*+])\s+(.*)$/.exec(expanded);
  if (unordered) {
    return { indent: unordered[1].length, ordered: false, text: unordered[3].trim() };
  }
  const ordered = /^( *)(\d+)\.\s+(.*)$/.exec(expanded);
  if (ordered) {
    return { indent: ordered[1].length, ordered: true, start: Number(ordered[2]), text: ordered[3].trim() };
  }
  return null;
}

function parseListBlock(lines: readonly string[], startIndex: number): { group: ListGroupNode; nextIndex: number } {
  const first = parseListLine(lines[startIndex])!;
  const root: ListGroupNode = {
    ordered: first.ordered,
    start: first.start,
    indent: first.indent,
    items: [{ text: first.text, children: [] }],
  };
  const stack: ListGroupNode[] = [root];
  let i = startIndex + 1;

  while (i < lines.length) {
    const raw = lines[i];
    const trimmed = raw.trim();
    if (!trimmed) break;
    if (isHorizontalRule(trimmed)) break;

    const parsed = parseListLine(raw);
    if (parsed) {
      while (stack.length > 1 && parsed.indent < stack[stack.length - 1].indent) {
        stack.pop();
      }
      const top = stack[stack.length - 1];
      if (parsed.indent > top.indent) {
        const parentItem = top.items[top.items.length - 1];
        const childGroup: ListGroupNode = {
          ordered: parsed.ordered,
          start: parsed.start,
          indent: parsed.indent,
          items: [{ text: parsed.text, children: [] }],
        };
        parentItem.children.push(childGroup);
        stack.push(childGroup);
      } else if (top.ordered === parsed.ordered) {
        top.items.push({ text: parsed.text, children: [] });
      } else if (stack.length === 1) {
        break;
      } else {
        stack.pop();
        const outer = stack[stack.length - 1];
        const siblingGroup: ListGroupNode = {
          ordered: parsed.ordered,
          start: parsed.start,
          indent: parsed.indent,
          items: [{ text: parsed.text, children: [] }],
        };
        outer.items[outer.items.length - 1].children.push(siblingGroup);
        stack.push(siblingGroup);
      }
      i++;
      continue;
    }

    if (isBlockBoundary(trimmed)) break;
    if (trimmed.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) break;

    const expanded = raw.replace(/^\t+/, tabs => "  ".repeat(tabs.length));
    const leadingSpaces = expanded.length - expanded.trimStart().length;
    const top = stack[stack.length - 1];
    if (leadingSpaces > top.indent) {
      const currentItem = top.items[top.items.length - 1];
      currentItem.text = joinWrappedLines([currentItem.text, trimmed]);
      i++;
      continue;
    }
    break;
  }

  return { group: root, nextIndex: i };
}

function renderListGroup(group: ListGroupNode, key: string, nested = false): ReactNode {
  const Tag = group.ordered ? "ol" : "ul";
  const cls = nested ? "ch-md-list ch-md-list-nested" : "ch-md-list";
  const startAttr = group.ordered && group.start !== undefined && group.start !== 1 ? group.start : undefined;
  return (
    <Tag className={cls} start={startAttr} key={key}>
      {group.items.map((item, idx) => (
        <li key={idx}>
          {renderInline(item.text)}
          {item.children.map((child, cIdx) => renderListGroup(child, `${key}-${idx}-${cIdx}`, true))}
        </li>
      ))}
    </Tag>
  );
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(timerRef.current), []);

  const handleCopy = () => {
    void navigator.clipboard?.writeText(code).then(() => {
      setCopied(true);
      clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 1500);
    }).catch(() => {});
  };

  return (
    <div className="ch-md-code-block">
      <div className="ch-md-code-head">
        <span className="ch-md-code-lang">{lang || "代码"}</span>
        <button
          type="button"
          className={`ch-md-code-copy${copied ? " copied" : ""}`}
          onClick={handleCopy}
        >
          {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
          <span>{copied ? "已复制" : "复制"}</span>
        </button>
      </div>
      <pre className="ch-md-code-pre">
        <code>{code}</code>
      </pre>
    </div>
  );
}

function parseMarkdownBlocks(content: string, streaming: boolean): ReactNode[] {
  const normalized = content.replace(/\r\n/g, "\n");
  const prepared = streaming ? closeUnclosedFence(normalized) : normalized;
  const lines = prepared.split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  let key = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    if (!trimmed) {
      i++;
      continue;
    }

    // 围栏代码块
    const fenceMatch = /^(`{3,})([^`]*)$/.exec(trimmed);
    if (fenceMatch) {
      const fenceLen = fenceMatch[1].length;
      const lang = fenceMatch[2].trim().split(/\s+/)[0] ?? "";
      const closeRe = new RegExp(`^\`{${fenceLen},}\\s*$`);
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !closeRe.test(lines[i].trim())) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++;
      blocks.push(<CodeBlock lang={lang} code={codeLines.join("\n")} key={key++} />);
      continue;
    }

    // H1~H6 标题
    const heading = /^(#{1,6})\s+(.+)$/.exec(trimmed);
    if (heading) {
      const level = heading[1].length;
      blocks.push(<div className={`ch-md-h ch-md-h${level}`} key={key++}>{renderInline(heading[2])}</div>);
      i++;
      continue;
    }

    // 水平分割线
    if (isHorizontalRule(trimmed)) {
      blocks.push(<hr className="ch-md-hr" key={key++} />);
      i++;
      continue;
    }

    // 管道表格
    if (trimmed.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim().includes("|") && lines[i].trim() !== "") {
        rows.push(splitTableRow(lines[i]));
        i++;
      }
      blocks.push(
        <div className="ch-table-wrap" key={key++}>
          <table className="ch-table">
            <thead>
              <tr>{headers.map((h, idx) => <th key={idx}>{renderInline(h)}</th>)}</tr>
            </thead>
            <tbody>
              {rows.map((row, rIdx) => (
                <tr key={rIdx}>
                  {headers.map((_, cIdx) => <td key={cIdx}>{renderInline(row[cIdx] ?? "")}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
      continue;
    }

    // 嵌套有序/无序列表
    if (parseListLine(line)) {
      const { group, nextIndex } = parseListBlock(lines, i);
      blocks.push(renderListGroup(group, `list-${key++}`));
      i = nextIndex;
      continue;
    }

    // 引用块
    if (/^>(?:\s|$)/.test(trimmed)) {
      const quoteParagraphs: string[][] = [[]];
      while (i < lines.length && /^>(?:\s|$)/.test(lines[i].trim())) {
        const inner = lines[i].trim().replace(/^>\s?/, "");
        if (!inner) {
          if (quoteParagraphs[quoteParagraphs.length - 1].length > 0) {
            quoteParagraphs.push([]);
          }
        } else {
          quoteParagraphs[quoteParagraphs.length - 1].push(inner);
        }
        i++;
      }
      const nonEmpty = quoteParagraphs.filter(p => p.length > 0);
      blocks.push(
        <blockquote className="ch-md-quote" key={key++}>
          {nonEmpty.length <= 1
            ? renderInline(joinWrappedLines(nonEmpty[0] ?? []))
            : nonEmpty.map((para, pIdx) => (
              <p className="ch-md-p" key={pIdx}>{renderInline(joinWrappedLines(para))}</p>
            ))}
        </blockquote>,
      );
      continue;
    }

    // 普通段落
    const para: string[] = [trimmed];
    i++;
    while (i < lines.length) {
      const nextTrimmed = lines[i].trim();
      if (!nextTrimmed || isBlockBoundary(nextTrimmed)) break;
      if (nextTrimmed.includes("|") && i + 1 < lines.length && isTableSeparator(lines[i + 1])) break;
      para.push(nextTrimmed);
      i++;
    }
    blocks.push(<p className="ch-md-p" key={key++}>{renderInline(joinWrappedLines(para))}</p>);
  }

  return blocks;
}

/**
 * 纯 React Markdown 渲染组件（不使用 dangerouslySetInnerHTML）。
 * 支持 H1~H6 标题、段落、带语言头栏与复制的代码块、嵌套列表、表格、引用块、安全外链与行内样式。
 */
export const MarkdownView = memo(function MarkdownView({
  content,
  streaming = false,
}: {
  content: string;
  streaming?: boolean;
}) {
  const blocks = useMemo(() => parseMarkdownBlocks(content, streaming), [content, streaming]);
  return <div className="ch-md">{blocks}</div>;
});
