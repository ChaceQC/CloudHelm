import { Highlight } from "prism-react-renderer";
import { Fragment } from "react";
import { cloudhelmPrismTheme } from "../prismTheme";

export interface FileCodeViewerProps {
  code: string;
  language: string;
  needleLower: string;
}

function renderHighlightedText(text: string, needleLower: string) {
  if (!needleLower || !text) return text;
  const lower = text.toLowerCase();
  if (!lower.includes(needleLower)) return text;

  const parts: Array<{ text: string; hit: boolean }> = [];
  let cursor = 0;
  let idx = lower.indexOf(needleLower, cursor);
  while (idx !== -1) {
    if (idx > cursor) parts.push({ text: text.slice(cursor, idx), hit: false });
    parts.push({ text: text.slice(idx, idx + needleLower.length), hit: true });
    cursor = idx + needleLower.length;
    idx = lower.indexOf(needleLower, cursor);
  }
  if (cursor < text.length) parts.push({ text: text.slice(cursor), hit: false });

  return parts.map((part, i) => (
    part.hit
      ? <mark key={i} className="ch-file-search-hit">{part.text}</mark>
      : <Fragment key={i}>{part.text}</Fragment>
  ));
}

export function FileCodeViewer({ code, language, needleLower }: FileCodeViewerProps) {
  return (
    <div className="ch-file-content-body">
      <Highlight theme={cloudhelmPrismTheme} code={code} language={language}>
        {({ className: prismClass, style, tokens, getLineProps, getTokenProps }) => (
          <pre className={`ch-file-code-pre ${prismClass}`} style={style}>
            <code>
              {tokens.map((line, lineIdx) => {
                const lineProps = getLineProps({ line });
                const rawLine = line.map(t => t.content).join("");
                const lineHit = Boolean(needleLower) && rawLine.toLowerCase().includes(needleLower);
                return (
                  <div
                    key={lineIdx}
                    {...lineProps}
                    className={`${lineProps.className ?? ""} ch-file-code-line${lineHit ? " is-match" : ""}`}
                  >
                    <span className="ch-file-code-ln" aria-hidden="true">
                      {lineIdx + 1}
                    </span>
                    <span className="ch-file-code-text">
                      {line.map((token, tokenIdx) => {
                        const tp = getTokenProps({ token });
                        return (
                          <span key={tokenIdx} {...tp}>
                            {needleLower
                              ? renderHighlightedText(token.content, needleLower)
                              : tp.children}
                          </span>
                        );
                      })}
                    </span>
                  </div>
                );
              })}
            </code>
          </pre>
        )}
      </Highlight>
    </div>
  );
}
