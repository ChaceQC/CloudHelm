import { invoke, isTauri } from "@tauri-apps/api/core";
import { Highlight } from "prism-react-renderer";
import {
  isValidElement,
  memo,
  type ReactNode,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { IconCheck, IconCopy } from "./Icons";
import { cloudhelmPrismTheme, normalizeCodeLanguage } from "./prismTheme";

export interface CodeBlockProps {
  code: string;
  language?: string;
  maxLines?: number;
  showLineNumbers?: boolean;
  className?: string;
}

export interface MarkdownViewProps {
  content: string;
  streaming?: boolean;
  maxCodeLines?: number;
  className?: string;
}

function isSafeHttpUrl(raw?: string | null): string | null {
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

function safeUrlTransform(url: string): string {
  return isSafeHttpUrl(url) ?? "";
}

function closeUnclosedFence(source: string): string {
  const lines = source.split("\n");
  let fenceChar = "";
  let fenceLen = 0;
  for (const line of lines) {
    const trimmed = line.trim();
    if (fenceLen === 0) {
      const openBacktick = /^(`{3,})([^`]*)$/.exec(trimmed);
      if (openBacktick) {
        fenceChar = "`";
        fenceLen = openBacktick[1].length;
        continue;
      }
      const openTilde = /^(~{3,})(.*)$/.exec(trimmed);
      if (openTilde) {
        fenceChar = "~";
        fenceLen = openTilde[1].length;
      }
    } else if (
      fenceChar === "`"
        ? new RegExp(`^\`{${fenceLen},}\\s*$`).test(trimmed)
        : new RegExp(`^~{${fenceLen},}\\s*$`).test(trimmed)
    ) {
      fenceChar = "";
      fenceLen = 0;
    }
  }
  return fenceLen > 0 ? `${source}\n${fenceChar.repeat(fenceLen)}` : source;
}

function extractNodeText(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(extractNodeText).join("");
  if (isValidElement<{ children?: ReactNode }>(node)) {
    return extractNodeText(node.props.children);
  }
  return "";
}

function extractLanguageFromClassName(className?: string): string | undefined {
  if (!className) return undefined;
  const match = /(?:^|\s)(?:language-|lang-)([^\s]+)/i.exec(className);
  return match?.[1];
}

export const CodeBlock = memo(function CodeBlock({
  code,
  language,
  maxLines,
  showLineNumbers = false,
  className,
}: CodeBlockProps) {
  const [copied, setCopied] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const timerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(timerRef.current), []);

  const normalizedLang = normalizeCodeLanguage(language);
  const normalizedCode = useMemo(() => code.replace(/\r\n/g, "\n"), [code]);
  const allLines = useMemo(() => normalizedCode.split("\n"), [normalizedCode]);
  const totalLines = allLines.length;
  const canCollapse = typeof maxLines === "number" && maxLines > 0 && totalLines > maxLines;
  const isCollapsed = canCollapse && !expanded;
  const visibleCode = useMemo(
    () => (isCollapsed ? allLines.slice(0, maxLines).join("\n") : normalizedCode),
    [allLines, isCollapsed, maxLines, normalizedCode],
  );
  const lineNumberWidth = `${String(totalLines).length}ch`;

  const handleCopy = () => {
    void navigator.clipboard?.writeText(normalizedCode).then(() => {
      setCopied(true);
      clearTimeout(timerRef.current);
      timerRef.current = setTimeout(() => setCopied(false), 1500);
    }).catch(() => {});
  };

  return (
    <div className={className ? `ch-md-code-block ${className}` : "ch-md-code-block"}>
      <div className="ch-md-code-head" style={{ minHeight: 32 }}>
        <span className="ch-md-code-lang">{normalizedLang}</span>
        <button
          type="button"
          className={`ch-md-code-copy${copied ? " copied" : ""}`}
          onClick={handleCopy}
        >
          {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
          <span>{copied ? "已复制" : "复制"}</span>
        </button>
      </div>

      <Highlight theme={cloudhelmPrismTheme} code={visibleCode} language={normalizedLang}>
        {({ className: prismClassName, style, tokens, getLineProps, getTokenProps }) => (
          <pre
            className={`ch-md-code-pre ${prismClassName}`}
            style={style}
          >
            <code>
              {tokens.map((line, lineIdx) => {
                const lineProps = getLineProps({ line });
                return (
                  <div
                    key={lineIdx}
                    {...lineProps}
                    style={{
                      ...lineProps.style,
                      minHeight: "1.55em",
                      ...(showLineNumbers ? { display: "flex", gap: 12 } : undefined),
                    }}
                  >
                    {showLineNumbers && (
                      <span
                        aria-hidden="true"
                        className="ch-md-code-ln"
                        style={{
                          minWidth: lineNumberWidth,
                          textAlign: "right",
                          userSelect: "none",
                          opacity: 0.55,
                          fontVariantNumeric: "tabular-nums",
                          flexShrink: 0,
                        }}
                      >
                        {lineIdx + 1}
                      </span>
                    )}
                    <span style={showLineNumbers ? { flex: 1, minWidth: 0 } : undefined}>
                      {line.map((token, tokenIdx) => (
                        <span key={tokenIdx} {...getTokenProps({ token })} />
                      ))}
                    </span>
                  </div>
                );
              })}
            </code>
          </pre>
        )}
      </Highlight>

      {canCollapse && (
        <button
          type="button"
          className="ch-md-code-expand"
          aria-expanded={expanded}
          onClick={() => setExpanded(prev => !prev)}
          style={{
            display: "block",
            width: "100%",
            padding: "5px 10px",
            border: "none",
            borderTop: "1px solid var(--border-subtle)",
            background: "var(--bg-subtle)",
            color: "var(--accent-text)",
            fontSize: "var(--text-xs)",
            cursor: "pointer",
            textAlign: "center",
          }}
        >
          {expanded ? "收起" : `展开全部（共 ${totalLines} 行）`}
        </button>
      )}
    </div>
  );
});

const REMARK_PLUGINS = [remarkGfm];

function buildMarkdownComponents(maxCodeLines?: number): Components {
  return {
    h1: ({ children }) => <h1 className="ch-md-h ch-md-h1">{children}</h1>,
    h2: ({ children }) => <h2 className="ch-md-h ch-md-h2">{children}</h2>,
    h3: ({ children }) => <h3 className="ch-md-h ch-md-h3">{children}</h3>,
    h4: ({ children }) => <h4 className="ch-md-h ch-md-h4">{children}</h4>,
    h5: ({ children }) => <h5 className="ch-md-h ch-md-h5">{children}</h5>,
    h6: ({ children }) => <h6 className="ch-md-h ch-md-h6">{children}</h6>,
    p: ({ children }) => <p className="ch-md-p">{children}</p>,
    del: ({ children }) => <del className="ch-md-del">{children}</del>,
    hr: () => <hr className="ch-md-hr" />,
    blockquote: ({ children }) => <blockquote className="ch-md-quote">{children}</blockquote>,
    ul: ({ children, className }) => (
      <ul className={className ? `ch-md-list ${className}` : "ch-md-list"}>{children}</ul>
    ),
    ol: ({ children, className, start }) => (
      <ol className={className ? `ch-md-list ${className}` : "ch-md-list"} start={start}>
        {children}
      </ol>
    ),
    table: ({ children }) => (
      <div className="ch-table-wrap">
        <table className="ch-table">{children}</table>
      </div>
    ),
    a: ({ href, title, children }) => {
      const safeUrl = isSafeHttpUrl(href);
      if (!safeUrl) {
        return <span>{children}</span>;
      }
      return (
        <a
          className="ch-md-link"
          href={safeUrl}
          title={title || safeUrl}
          rel="noopener noreferrer"
          onClick={e => {
            e.preventDefault();
            openExternalUrl(safeUrl);
          }}
        >
          {children}
        </a>
      );
    },
    pre: ({ children }) => {
      if (isValidElement<{ className?: string; children?: ReactNode }>(children)) {
        const rawCode = extractNodeText(children.props.children).replace(/\n$/, "");
        const lang = extractLanguageFromClassName(children.props.className);
        return <CodeBlock code={rawCode} language={lang} maxLines={maxCodeLines} />;
      }
      return <pre className="ch-md-code-pre">{children}</pre>;
    },
    code: ({ className, children }) => (
      <code className={className ? `ch-code-inline ${className}` : "ch-code-inline"}>
        {children}
      </code>
    ),
  };
}

/**
 * 基于 react-markdown + remark-gfm + prism-react-renderer 的 Markdown 渲染组件。
 * 不启用原始 HTML 注入，链接仅允许 http/https 协议并通过安全外链打开。
 */
export const MarkdownView = memo(function MarkdownView({
  content,
  streaming = false,
  maxCodeLines,
  className,
}: MarkdownViewProps) {
  const prepared = useMemo(() => {
    const normalized = content.replace(/\r\n/g, "\n");
    return streaming ? closeUnclosedFence(normalized) : normalized;
  }, [content, streaming]);

  const components = useMemo(() => buildMarkdownComponents(maxCodeLines), [maxCodeLines]);

  return (
    <div className={className ? `ch-md ${className}` : "ch-md"}>
      <Markdown
        remarkPlugins={REMARK_PLUGINS}
        urlTransform={safeUrlTransform}
        components={components}
      >
        {prepared}
      </Markdown>
    </div>
  );
});
