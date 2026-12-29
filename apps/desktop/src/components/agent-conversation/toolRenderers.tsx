import { Highlight } from "prism-react-renderer";
import { useMemo } from "react";
import type { AgentToolIoView } from "../../types";
import { IconArrowUpRight, IconCheck, IconCopy } from "../Icons";
import { isSafeHttpUrl, openSafeExternalUrl } from "./sessionFormatters";
import type { ToolCallFeedItem } from "./sessionStreamReducer";
import { asNum, asRecord, asStr, cloudhelmPrismTheme, useCopyText } from "./toolCodeViews";

export {
  cloudhelmPrismTheme,
  CodeToolView,
  DiffToolView,
  inferPrismLanguage,
  TerminalToolView,
} from "./toolCodeViews";

interface CodeHit {
  path: string;
  line: number | null;
  snippet: string;
}

interface WebHit {
  title: string;
  url: string;
  snippet: string;
}

const JSON_HIGHLIGHT_MAX_CHARS = 16000;

function isEmptyJsonObject(raw: unknown, formatted: string): boolean {
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    return Object.keys(raw as Record<string, unknown>).length === 0;
  }
  const trimmed = formatted.trim();
  return trimmed === "{}" || trimmed === "{\n}";
}

function JsonCodeContent({ code }: { code: string }) {
  const trimmed = code.trim();
  const shouldHighlight = trimmed.length <= JSON_HIGHLIGHT_MAX_CHARS
    && (trimmed.startsWith("{") || trimmed.startsWith("["));

  if (!shouldHighlight) {
    return <pre className="ch-tool-json-pre">{code}</pre>;
  }

  return (
    <Highlight theme={cloudhelmPrismTheme} code={code} language="json">
      {({ tokens, getLineProps, getTokenProps }) => (
        <pre className="ch-tool-json-pre">
          {tokens.map((line, i) => (
            <div key={i} {...getLineProps({ line, className: "ch-tool-json-line" })}>
              {line.map((token, key) => <span key={key} {...getTokenProps({ token })} />)}
            </div>
          ))}
        </pre>
      )}
    </Highlight>
  );
}

export function SearchToolView({ item, io }: { item: ToolCallFeedItem; io?: AgentToolIoView | null }) {
  const args = asRecord(io?.arguments);
  const out = asRecord(io?.output);
  const query = asStr(args?.query) ?? "";
  const glob = asStr(args?.glob);
  const isWeb = (item.action || item.toolName).includes("web");

  const webHits = useMemo<WebHit[]>(() => {
    const list = Array.isArray(out?.results) ? out.results : Array.isArray(out?.hits) ? out.hits : [];
    const parsed: WebHit[] = [];
    for (const raw of list) {
      const rec = asRecord(raw);
      const url = asStr(rec?.url);
      if (!url) continue;
      parsed.push({
        title: asStr(rec?.title) ?? url,
        url,
        snippet: asStr(rec?.snippet) ?? asStr(rec?.content) ?? "",
      });
    }
    return parsed;
  }, [out]);

  const groupedCodeHits = useMemo(() => {
    const hits: CodeHit[] = [];
    if (Array.isArray(out?.matches)) {
      for (const raw of out.matches) {
        const rec = asRecord(raw);
        if (!rec) continue;
        hits.push({
          path: asStr(rec.path) ?? "未知文件",
          line: asNum(rec.line),
          snippet: asStr(rec.snippet) ?? "",
        });
      }
    } else if (!isWeb && item.outputSummary) {
      for (const rawLine of item.outputSummary.split("\n")) {
        const m = /^([^:\s][^:]*):(\d+):\s?(.*)$/.exec(rawLine);
        if (m) hits.push({ path: m[1], line: Number(m[2]), snippet: m[3] });
      }
    }
    const groups = new Map<string, CodeHit[]>();
    for (const hit of hits) {
      const list = groups.get(hit.path) ?? [];
      list.push(hit);
      groups.set(hit.path, list);
    }
    return { total: hits.length, groups: Array.from(groups.entries()) };
  }, [out, isWeb, item.outputSummary]);

  if (isWeb) {
    return (
      <div className="ch-stack-sm">
        <div className="ch-tool-meta-bar">
          <span className="ch-truncate">搜索词：{query || item.argumentsSummary || "—"}</span>
          <span className="ch-tabular ch-flex-none">{webHits.length} 条结果</span>
        </div>
        {webHits.length > 0 ? (
          <div className="ch-tool-search-groups">
            {webHits.map((hit, idx) => {
              const safe = isSafeHttpUrl(hit.url);
              return (
                <div key={idx} className="ch-tool-web-card">
                  {safe ? (
                    <a
                      className="ch-tool-web-title"
                      href={safe}
                      onClick={e => { e.preventDefault(); openSafeExternalUrl(safe); }}
                    >
                      <span>{hit.title}</span>
                      <IconArrowUpRight size={14} />
                    </a>
                  ) : (
                    <span className="ch-tool-web-title">{hit.title}</span>
                  )}
                  <span className="ch-tool-web-url">{hit.url}</span>
                  {hit.snippet && <span className="ch-tool-web-snippet">{hit.snippet}</span>}
                </div>
              );
            })}
          </div>
        ) : (
          <div className="ch-tool-empty-note">{item.outputSummary || "暂无网页搜索结果"}</div>
        )}
      </div>
    );
  }

  return (
    <div className="ch-stack-sm">
      <div className="ch-tool-meta-bar">
        <span className="ch-truncate">
          搜索：{query ? <code className="ch-code-inline">{query}</code> : (item.argumentsSummary || "—")}
          {glob ? ` · ${glob}` : ""}
        </span>
        <span className="ch-tabular ch-flex-none">{groupedCodeHits.total} 处命中</span>
      </div>
      {groupedCodeHits.groups.length > 0 ? (
        <div className="ch-tool-search-groups">
          {groupedCodeHits.groups.map(([filePath, list]) => (
            <div key={filePath} className="ch-tool-search-file">
              <div className="ch-tool-search-file-head">
                <span className="ch-truncate">{filePath}</span>
                <span className="ch-tabular">{list.length}</span>
              </div>
              {list.map((hit, idx) => (
                <div key={idx} className="ch-tool-search-hit">
                  <span className="ch-tool-search-ln">{hit.line ?? ""}</span>
                  <span className="ch-tool-search-snippet">{hit.snippet}</span>
                </div>
              ))}
            </div>
          ))}
        </div>
      ) : (
        <div className="ch-tool-empty-note">{item.outputSummary || "未找到匹配内容"}</div>
      )}
    </div>
  );
}

export function SubagentToolView({
  item,
  io,
  onSelectSubagent,
}: {
  item: ToolCallFeedItem;
  io?: AgentToolIoView | null;
  onSelectSubagent?: (childSessionId: string) => void;
}) {
  const args = asRecord(io?.arguments);
  const out = asRecord(io?.output);
  const childSessionId = asStr(out?.child_session_id) ?? asStr(out?.session_id) ?? asStr(args?.child_session_id);
  const title = asStr(out?.title) ?? asStr(args?.title);
  const summary = asStr(out?.summary)
    ?? asStr(out?.last_summary)
    ?? asStr(args?.goal)
    ?? asStr(args?.content)
    ?? item.summary
    ?? item.outputSummary;
  const changedFiles = Array.isArray(out?.changed_files)
    ? out.changed_files.filter((f): f is string => typeof f === "string")
    : [];

  return (
    <div className="ch-tool-subagent-panel">
      {(title || childSessionId) && (
        <div className="ch-row-between">
          <div className="ch-tool-subagent-head">
            {title && <strong>{title}</strong>}
            {childSessionId && <span className="ch-code-tag">{childSessionId}</span>}
          </div>
          {childSessionId && onSelectSubagent && (
            <button type="button" className="ch-btn ch-btn-sm" onClick={() => onSelectSubagent(childSessionId)}>
              <span>切换到子会话</span>
              <IconArrowUpRight size={14} />
            </button>
          )}
        </div>
      )}
      {summary && <div className="ch-tool-subagent-summary">{summary}</div>}
      {changedFiles.length > 0 && (
        <div className="ch-subagent-files">
          {changedFiles.map(file => <span key={file} className="ch-subagent-file-chip">{file}</span>)}
        </div>
      )}
    </div>
  );
}

export function JsonToolView({ item, io }: { item: ToolCallFeedItem; io?: AgentToolIoView | null }) {
  const { copied, copy } = useCopyText();
  const formattedArgs = useMemo(
    () => (io?.arguments !== undefined && io?.arguments !== null
      ? JSON.stringify(io.arguments, null, 2)
      : item.argumentsSummary ?? ""),
    [io?.arguments, item.argumentsSummary],
  );
  const formattedOut = useMemo(
    () => (io?.output != null ? JSON.stringify(io.output, null, 2) : item.outputSummary ?? ""),
    [io?.output, item.outputSummary],
  );

  const hasArgs = formattedArgs.trim().length > 0;
  const hasOut = formattedOut.trim().length > 0;
  const argsIsEmptyObj = hasArgs && isEmptyJsonObject(io?.arguments, formattedArgs);
  const showArgsSection = hasArgs && !argsIsEmptyObj;

  const copyPayload = argsIsEmptyObj && hasOut
    ? formattedOut
    : [hasArgs ? `// 参数\n${formattedArgs}` : "", hasOut ? `// 输出\n${formattedOut}` : ""]
        .filter(Boolean)
        .join("\n\n");

  const copyBtn = copyPayload ? (
    <button
      type="button"
      className={`ch-copy-icon-btn${copied ? " copied" : ""}`}
      onClick={() => copy(copyPayload)}
    >
      {copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
      <span>{copied ? "已复制" : "复制 JSON"}</span>
    </button>
  ) : null;

  if (!hasArgs && !hasOut) {
    return <div className="ch-tool-empty-note">暂无参数或输出内容</div>;
  }

  if (argsIsEmptyObj && !hasOut) {
    return (
      <div className="ch-tool-json">
        <div className="ch-tool-json-head">
          <span className="ch-tool-json-label-group">
            <span className="ch-tool-json-label">输入</span>
            <span className="ch-tool-json-empty-chip">{"{}"}</span>
            <span className="ch-tool-json-hint">暂无输出</span>
          </span>
          {copyBtn}
        </div>
      </div>
    );
  }

  return (
    <div className="ch-tool-json">
      {showArgsSection && (
        <div className="ch-tool-json-section">
          <div className="ch-tool-json-head">
            <span className="ch-tool-json-label">输入</span>
            {copyBtn}
          </div>
          <JsonCodeContent code={formattedArgs} />
        </div>
      )}
      {hasOut && (
        <div className="ch-tool-json-section">
          <div className="ch-tool-json-head">
            <span className="ch-tool-json-label-group">
              <span className="ch-tool-json-label">输出</span>
              {argsIsEmptyObj && <span className="ch-tool-json-empty-chip">输入 {"{}"}</span>}
            </span>
            {!showArgsSection && copyBtn}
          </div>
          <JsonCodeContent code={formattedOut} />
        </div>
      )}
    </div>
  );
}
