import { invoke, isTauri } from "@tauri-apps/api/core";
import { Highlight } from "prism-react-renderer";
import {
  isValidElement,
  memo,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import Markdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { downloadFile } from "../api";
import { explainError } from "../lib/status";
import { IconCheck, IconCopy } from "./Icons";
import "./markdownFileLink.css";
import { cloudhelmPrismTheme, normalizeCodeLanguage } from "./prismTheme";

export interface CodeBlockProps {
  code: string;
  language?: string;
  maxLines?: number;
  showLineNumbers?: boolean;
  className?: string;
}

export interface MarkdownFileContext {
  projectId?: string;
  sourceId?: string;
  workspaceId?: string;
  generation?: string;
}

export type ParsedMarkdownFileLinkKind =
  | "workspace-file"
  | "workspace-archive"
  | "repo-file"
  | "repo-archive";

export interface ParsedMarkdownFileLink {
  kind: ParsedMarkdownFileLinkKind;
  path: string;
  isArchive: boolean;
  suggestedFilename: string;
  route: string | null;
  missingContextReason?: string;
  explicitScheme: boolean;
}

export interface MarkdownViewProps {
  content: string;
  streaming?: boolean;
  maxCodeLines?: number;
  className?: string;
  fileContext?: MarkdownFileContext;
}

const MAX_RELATIVE_PATH_LENGTH = 1024;
const MAX_PATH_SEGMENTS = 32;
const CONTROL_CHAR_RE = /[\u0000-\u001f\u007f]/;
const INVALID_PATH_CHAR_RE = /[\\?#:<>|"*]/;
const SCHEME_PREFIX_RE = /^[a-zA-Z][a-zA-Z0-9+.-]*:/;
const CLOUDHELM_FILE_SCHEME_RE = /^cloudhelm-file:\/\/([^/?#]+)(?:\/(.*))?$/i;
const WINDOWS_DRIVE_RE = /^[a-zA-Z]:/;
const KNOWN_EXTENSIONLESS_FILES = new Set([
  "makefile",
  "dockerfile",
  "containerfile",
  "license",
  "readme",
  "notice",
  "procfile",
  "vagrantfile",
]);
const ARCHIVE_EXT_RE = /\.(?:zip|tar|gz|tgz|tar\.gz|7z|rar)$/i;
const MISSING_FILE_CONTEXT_TEXT = "当前视图未关联工作区或仓库";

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

function normalizeSafeRelativePath(
  raw: string,
  options: { allowEmpty: boolean; allowLeadingSlash: boolean; allowTrailingSlash: boolean },
): string | null {
  if (
    typeof raw !== "string"
    || raw.length > MAX_RELATIVE_PATH_LENGTH * 3
    || raw.includes("\\")
    || CONTROL_CHAR_RE.test(raw)
    || raw.includes("?")
    || raw.includes("#")
  ) {
    return null;
  }
  let decoded: string;
  try {
    decoded = decodeURIComponent(raw);
  } catch {
    return null;
  }
  if (
    decoded.length > MAX_RELATIVE_PATH_LENGTH
    || CONTROL_CHAR_RE.test(decoded)
    || INVALID_PATH_CHAR_RE.test(decoded)
  ) {
    return null;
  }
  if (!options.allowLeadingSlash && decoded.startsWith("/")) {
    return null;
  }

  let cleaned = decoded;
  while (cleaned.startsWith("./") || (options.allowLeadingSlash && cleaned.startsWith("/"))) {
    cleaned = cleaned.startsWith("./") ? cleaned.slice(2) : cleaned.slice(1);
  }
  if (options.allowTrailingSlash) {
    while (cleaned.endsWith("/")) cleaned = cleaned.slice(0, -1);
  } else if (cleaned.endsWith("/")) {
    return null;
  }

  if (cleaned === "" || cleaned === ".") {
    return options.allowEmpty ? "" : null;
  }

  const segments = cleaned.split("/");
  if (segments.length > MAX_PATH_SEGMENTS) return null;
  for (const segment of segments) {
    if (
      !segment
      || segment === "."
      || segment === ".."
      || segment.toLowerCase() === ".git"
      || WINDOWS_DRIVE_RE.test(segment)
      || segment.endsWith(".")
      || segment.endsWith(" ")
    ) {
      return null;
    }
  }
  const normalized = segments.join("/");
  if (normalized.length > MAX_RELATIVE_PATH_LENGTH) return null;
  return normalized;
}

function lastPathSegment(path: string, fallback: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] || fallback;
}

function archiveSuggestedName(path: string, fallback: string): string {
  const base = path ? lastPathSegment(path, fallback) : fallback;
  return base.toLowerCase().endsWith(".zip") ? base : `${base}.zip`;
}

function looksLikeRelativeFilePath(normalizedPath: string): boolean {
  if (normalizedPath.includes("/")) return true;
  if (normalizedPath.includes(".") && normalizedPath.length > 1) return true;
  return KNOWN_EXTENSIONLESS_FILES.has(normalizedPath.toLowerCase());
}

/**
 * 解析 Markdown 中的 `cloudhelm-file://` 下载链接，以及存在文件上下文时的安全相对路径链接。
 * 严格拦截 `javascript:`、`data:`、`file://`、`..`、反斜杠、控制字符与 `.git` 路径。
 */
export function parseMarkdownFileLink(
  href?: string | null,
  fileContext?: MarkdownFileContext,
): ParsedMarkdownFileLink | null {
  if (!href || typeof href !== "string") return null;
  const raw = href.trim();
  if (!raw || raw.length > MAX_RELATIVE_PATH_LENGTH * 3 + 64 || CONTROL_CHAR_RE.test(raw) || raw.includes("\\")) {
    return null;
  }

  const workspaceId = fileContext?.workspaceId?.trim() || "";
  const projectId = fileContext?.projectId?.trim() || "";
  const sourceId = fileContext?.sourceId?.trim() || "";

  if (raw.toLowerCase().startsWith("cloudhelm-file://")) {
    const match = CLOUDHELM_FILE_SCHEME_RE.exec(raw);
    if (!match) return null;
    const host = match[1].toLowerCase();
    const rawRest = match[2] ?? "";

    if (host === "workspace") {
      const path = normalizeSafeRelativePath(rawRest, {
        allowEmpty: false,
        allowLeadingSlash: true,
        allowTrailingSlash: false,
      });
      if (!path) return null;
      const route = workspaceId
        ? `/api/workspaces/${encodeURIComponent(workspaceId)}/raw?path=${encodeURIComponent(path)}&download=1`
        : null;
      return {
        kind: "workspace-file",
        path,
        isArchive: false,
        suggestedFilename: lastPathSegment(path, "download"),
        route,
        missingContextReason: route ? undefined : MISSING_FILE_CONTEXT_TEXT,
        explicitScheme: true,
      };
    }

    if (host === "workspace-archive") {
      const path = normalizeSafeRelativePath(rawRest, {
        allowEmpty: true,
        allowLeadingSlash: true,
        allowTrailingSlash: true,
      });
      if (path === null) return null;
      const route = workspaceId
        ? path
          ? `/api/workspaces/${encodeURIComponent(workspaceId)}/archive?path=${encodeURIComponent(path)}&format=zip`
          : `/api/workspaces/${encodeURIComponent(workspaceId)}/archive?format=zip`
        : null;
      return {
        kind: "workspace-archive",
        path,
        isArchive: true,
        suggestedFilename: archiveSuggestedName(path, "workspace"),
        route,
        missingContextReason: route ? undefined : MISSING_FILE_CONTEXT_TEXT,
        explicitScheme: true,
      };
    }

    if (host === "repo") {
      const path = normalizeSafeRelativePath(rawRest, {
        allowEmpty: false,
        allowLeadingSlash: true,
        allowTrailingSlash: false,
      });
      if (!path) return null;
      const route = projectId && sourceId
        ? `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(sourceId)}/raw?path=${encodeURIComponent(path)}&download=1`
        : null;
      return {
        kind: "repo-file",
        path,
        isArchive: false,
        suggestedFilename: lastPathSegment(path, "download"),
        route,
        missingContextReason: route ? undefined : MISSING_FILE_CONTEXT_TEXT,
        explicitScheme: true,
      };
    }

    if (host === "repo-archive") {
      const path = normalizeSafeRelativePath(rawRest, {
        allowEmpty: true,
        allowLeadingSlash: true,
        allowTrailingSlash: true,
      });
      if (path === null) return null;
      const route = projectId && sourceId
        ? path
          ? `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(sourceId)}/archive?path=${encodeURIComponent(path)}&format=zip`
          : `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(sourceId)}/archive?format=zip`
        : null;
      return {
        kind: "repo-archive",
        path,
        isArchive: true,
        suggestedFilename: archiveSuggestedName(path, "repository"),
        route,
        missingContextReason: route ? undefined : MISSING_FILE_CONTEXT_TEXT,
        explicitScheme: true,
      };
    }

    return null;
  }

  // 智能兼容普通相对路径链接：仅在存在工作区或仓库上下文时生效，拒绝锚点、协议相对链接和一切带协议头的 URL
  if (!workspaceId && !(projectId && sourceId)) return null;
  if (raw.startsWith("#") || raw.startsWith("//") || raw.startsWith("/") || SCHEME_PREFIX_RE.test(raw)) {
    return null;
  }

  const path = normalizeSafeRelativePath(raw, {
    allowEmpty: false,
    allowLeadingSlash: false,
    allowTrailingSlash: false,
  });
  if (!path || !looksLikeRelativeFilePath(path)) return null;

  if (workspaceId) {
    return {
      kind: "workspace-file",
      path,
      isArchive: false,
      suggestedFilename: lastPathSegment(path, "download"),
      route: `/api/workspaces/${encodeURIComponent(workspaceId)}/raw?path=${encodeURIComponent(path)}&download=1`,
      explicitScheme: false,
    };
  }

  return {
    kind: "repo-file",
    path,
    isArchive: false,
    suggestedFilename: lastPathSegment(path, "download"),
    route: `/api/projects/${encodeURIComponent(projectId)}/repositories/${encodeURIComponent(sourceId)}/raw?path=${encodeURIComponent(path)}&download=1`,
    explicitScheme: false,
  };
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

function FileTypeSvg({ archive }: { archive: boolean }) {
  if (archive) {
    return (
      <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path
          d="M3.5 2h6.2L13 5.3V13a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1Z"
          stroke="currentColor"
          strokeWidth="1.35"
          strokeLinejoin="round"
        />
        <path d="M9.5 2v3.5H13" stroke="currentColor" strokeWidth="1.25" strokeLinejoin="round" />
        <path
          d="M6.5 4.5h1M7.5 6.5h1M6.5 8.5h1M7.5 10.5h1"
          stroke="currentColor"
          strokeWidth="1.35"
          strokeLinecap="round"
        />
      </svg>
    );
  }
  return (
    <svg width="13" height="13" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M3.5 2h6.2L13 5.3V13a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1V3a1 1 0 0 1 1-1Z"
        stroke="currentColor"
        strokeWidth="1.35"
        strokeLinejoin="round"
      />
      <path d="M9.5 2v3.5H13" stroke="currentColor" strokeWidth="1.25" strokeLinejoin="round" />
      <path d="M5.5 8.5h5M5.5 11h3.5" stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" />
    </svg>
  );
}

function DownloadArrowSvg() {
  return (
    <svg width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M8 2.5v7.5m0 0L5.2 7.2M8 10l2.8-2.8" stroke="currentColor" strokeWidth="1.45" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M3 12.8h10" stroke="currentColor" strokeWidth="1.45" strokeLinecap="round" />
    </svg>
  );
}

function DownloadSpinnerSvg() {
  return (
    <svg className="ch-md-file-link-spinner" width="12" height="12" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="8" cy="8" r="5.5" stroke="currentColor" strokeOpacity="0.28" strokeWidth="1.6" />
      <path d="M13.5 8A5.5 5.5 0 0 0 8 2.5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function FileDownloadLink({
  parsed,
  generation,
  title,
  children,
}: {
  parsed: ParsedMarkdownFileLink;
  generation?: string;
  title?: string;
  children: ReactNode;
}) {
  const [status, setStatus] = useState<"idle" | "downloading" | "saved" | "error">("idle");
  const [errorText, setErrorText] = useState("");
  const resetTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => () => clearTimeout(resetTimerRef.current), []);

  const isDisabled = !parsed.route;
  const isArchiveIcon = parsed.isArchive || ARCHIVE_EXT_RE.test(parsed.suggestedFilename);

  const triggerDownload = useCallback(async () => {
    if (!parsed.route || status === "downloading") return;
    clearTimeout(resetTimerRef.current);
    setStatus("downloading");
    setErrorText("");
    try {
      const reply = await downloadFile({
        generation,
        route: parsed.route,
        suggestedFilename: parsed.suggestedFilename,
      });
      if (reply.cancelled) {
        setStatus("idle");
        return;
      }
      setStatus("saved");
      resetTimerRef.current = setTimeout(() => {
        setStatus("idle");
      }, 3000);
    } catch (error) {
      const explained = explainError(error);
      setErrorText(explained.title);
      setStatus("error");
      resetTimerRef.current = setTimeout(() => {
        setStatus("idle");
        setErrorText("");
      }, 6000);
    }
  }, [generation, parsed.route, parsed.suggestedFilename, status]);

  const handleClick = (e: MouseEvent<HTMLAnchorElement>) => {
    e.preventDefault();
    if (isDisabled) return;
    void triggerDownload();
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLAnchorElement>) => {
    if (e.key === " ") {
      e.preventDefault();
      if (!isDisabled) void triggerDownload();
    }
  };

  const tooltip = isDisabled
    ? (parsed.missingContextReason ?? MISSING_FILE_CONTEXT_TEXT)
    : status === "error" && errorText
      ? `下载失败：${errorText}（点击重试）`
      : title || `点击下载 ${parsed.path || parsed.suggestedFilename}`;

  const classNames = [
    "ch-md-file-link",
    isDisabled ? "is-disabled" : "",
    status === "downloading" ? "is-downloading" : "",
    status === "saved" ? "is-saved" : "",
    status === "error" ? "is-error" : "",
  ].filter(Boolean).join(" ");

  return (
    <a
      href="#"
      role="button"
      className={classNames}
      title={tooltip}
      aria-disabled={isDisabled ? "true" : undefined}
      aria-busy={status === "downloading" ? "true" : undefined}
      data-file-kind={parsed.kind}
      data-file-path={parsed.path}
      onClick={handleClick}
      onKeyDown={handleKeyDown}
    >
      <span className="ch-md-file-link-icon">
        <FileTypeSvg archive={isArchiveIcon} />
      </span>
      <span className="ch-md-file-link-label">{children}</span>
      <span className="ch-md-file-link-action">
        {status === "downloading" ? (
          <>
            <DownloadSpinnerSvg />
            <span className="ch-md-file-link-state">下载中…</span>
          </>
        ) : status === "saved" ? (
          <>
            <IconCheck size={12} />
            <span className="ch-md-file-link-state">已保存</span>
          </>
        ) : status === "error" ? (
          <span className="ch-md-file-link-state" role="status">
            下载失败{errorText ? ` · ${errorText}` : ""}
          </span>
        ) : isDisabled ? (
          <span className="ch-md-file-link-state">未关联工作区</span>
        ) : (
          <DownloadArrowSvg />
        )}
      </span>
    </a>
  );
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
                        style={{ minWidth: lineNumberWidth }}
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
        >
          {expanded ? "收起" : `展开全部（共 ${totalLines} 行）`}
        </button>
      )}
    </div>
  );
});

const REMARK_PLUGINS = [remarkGfm];

function buildMarkdownComponents(
  maxCodeLines?: number,
  fileContext?: MarkdownFileContext,
): Components {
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
      const fileLink = parseMarkdownFileLink(href, fileContext);
      if (fileLink) {
        return (
          <FileDownloadLink
            parsed={fileLink}
            generation={fileContext?.generation}
            title={title}
          >
            {children}
          </FileDownloadLink>
        );
      }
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
 * 不启用原始 HTML 注入，链接仅允许 http/https 外链及受校验的文件下载协议。
 */
export const MarkdownView = memo(function MarkdownView({
  content,
  streaming = false,
  maxCodeLines,
  className,
  fileContext,
}: MarkdownViewProps) {
  const prepared = useMemo(() => {
    const normalized = content.replace(/\r\n/g, "\n");
    return streaming ? closeUnclosedFence(normalized) : normalized;
  }, [content, streaming]);

  const urlTransform = useCallback((url: string, key?: string, node?: { tagName?: string }): string => {
    const safeHttp = isSafeHttpUrl(url);
    if (safeHttp) return safeHttp;
    if ((!key || key === "href") && (!node?.tagName || node.tagName === "a")) {
      if (parseMarkdownFileLink(url, fileContext)) {
        return url.trim();
      }
    }
    return "";
  }, [fileContext]);

  const components = useMemo(
    () => buildMarkdownComponents(maxCodeLines, fileContext),
    [maxCodeLines, fileContext],
  );

  return (
    <div className={className ? `ch-md ${className}` : "ch-md"}>
      <Markdown
        remarkPlugins={REMARK_PLUGINS}
        urlTransform={urlTransform}
        components={components}
      >
        {prepared}
      </Markdown>
    </div>
  );
});
