import { useMemo } from "react";
import type { AgentToolIoView } from "../../types";
import { IconArrowUpRight, IconCheck, IconCopy } from "../Icons";
import { isSafeHttpUrl, openSafeExternalUrl } from "./sessionFormatters";
import type { ToolCallFeedItem } from "./sessionStreamReducer";
import { asNum, asRecord, asStr, useCopyText } from "./toolCodeViews";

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
        <div className="ch-row-between" style={{ fontSize: "var(--text-xs)", color: "var(--text-muted)" }}>
          <span>搜索词：{query || item.argumentsSummary || "—"}</span>
          <span className="ch-tabular">{webHits.length} 条结果</span>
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
          <div className="ch-muted">{item.outputSummary || "暂无网页搜索结果"}</div>
        )}
      </div>
    );
  }

  return (
    <div className="ch-stack-sm">
      <div className="ch-row-between" style={{ fontSize: "var(--text-xs)", color: "var(--text-muted)" }}>
        <span>
          搜索：{query ? <code className="ch-code-inline">{query}</code> : (item.argumentsSummary || "—")}
          {glob ? ` · ${glob}` : ""}
        </span>
        <span className="ch-tabular">{groupedCodeHits.total} 处命中</span>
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
        <div className="ch-muted">{item.outputSummary || "未找到匹配内容"}</div>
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
    <div className="ch-stack-sm">
      {(title || childSessionId) && (
        <div className="ch-row-between">
          <div className="ch-row" style={{ gap: 6, flexWrap: "wrap" }}>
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
      {summary && <div className="ch-secondary" style={{ fontSize: "var(--text-sm)", whiteSpace: "pre-wrap" }}>{summary}</div>}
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
    () => (io?.arguments ? JSON.stringify(io.arguments, null, 2) : item.argumentsSummary ?? ""),
    [io?.arguments, item.argumentsSummary],
  );
  const formattedOut = useMemo(
    () => (io?.output != null ? JSON.stringify(io.output, null, 2) : item.outputSummary ?? ""),
    [io?.output, item.outputSummary],
  );
  const combined = [formattedArgs ? `// 参数\n${formattedArgs}` : "", formattedOut ? `// 输出\n${formattedOut}` : ""]
    .filter(Boolean)
    .join("\n\n");

  return (
    <div className="ch-tool-json-grid">
      <div className="ch-row-between">
        <span className="ch-muted">结构化入参与结果</span>
        {combined && (
          <button type="button" className={`ch-copy-icon-btn${copied ? " copied" : ""}`} onClick={() => copy(combined)}>
            {copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
            <span>{copied ? "已复制" : "复制 JSON"}</span>
          </button>
        )}
      </div>
      {formattedArgs && (
        <div className="ch-tool-json-block">
          <div className="ch-tool-subhead"><span>输入参数</span></div>
          <pre className="ch-tool-json-pre">{formattedArgs}</pre>
        </div>
      )}
      {formattedOut && (
        <div className="ch-tool-json-block">
          <div className="ch-tool-subhead"><span>返回结果</span></div>
          <pre className="ch-tool-json-pre">{formattedOut}</pre>
        </div>
      )}
      {!formattedArgs && !formattedOut && <div className="ch-muted">暂无参数或输出内容</div>}
    </div>
  );
}
